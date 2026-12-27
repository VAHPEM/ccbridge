# -*- coding: utf-8 -*-
"""`plan_rule`: a plan's step closes by itself when its tasks are finished, never too much, and opens again with a new task."""
import threading
import time
import unittest
from unittest import mock

from plan_steps_world import World
from test_tasks import git

from ccbridge import config, next_step, orch_finish, orch_owner, orch_person, pause, plan_own, plan_rule, plan_ties, stopall


class TestPlanStepsClose(World):
    def test_plan_step_waits_for_all_its_tasks(self):
        p = self.plan()
        a, b = self.task(p, "P1"), self.task(p, "P1")
        self.end(a)
        self.assertEqual(self.sweep(), [])
        self.assertEqual(self.status(p, "P1"), "todo")
        self.end(b, commit=None, merged=False)
        self.assertIn("P1 closed", "\n".join(self.sweep()))
        self.assertEqual((self.status(p, "P1"), self.status(p, "P2")), ("done", "todo"))
        said = self.evidence(p)[-1]["content"]
        self.assertIn(f"{a.id}: merged into main as {a.data['commit']}", said)
        self.assertIn(f"{b.id}: finished without a commit", said)
        self.assertEqual({e["actor"] for e in self.ledger(p)["events"]}, {"orchestrator"})
        self.assertIn("by rule: P1 closed", self.decisions(p))

    def test_plan_step_closes_once(self):
        p = self.plan()
        self.end(self.task(p, "P1"))
        self.sweep()
        n = len(self.ledger(p)["events"])
        self.assertEqual((self.sweep(), self.sweep()), ([], []))
        self.assertEqual(len(self.ledger(p)["events"]), n)

    def test_plan_step_closes_once_with_two_rounds_at_work(self):
        p = self.plan()
        self.end(self.task(p, "P1"))
        ts = [threading.Thread(target=plan_rule._plan, args=(self.cfg, p, 5.0)) for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(self.status(p, "P1"), "done")
        self.assertEqual(len(self.evidence(p)), 1)
        self.assertEqual(self.decisions(p).count("by rule: P1 closed"), 1)

    def test_plan_step_closes_when_the_last_task_finishes(self):
        """`finish_close`: `task finish` and the merge queue both end a task there."""
        for queued in (False, True):
            p = self.plan(title=f"Plan {queued}")
            first, t = self.task(p, "P1"), self.task(p, "P1")
            with mock.patch.object(orch_finish, "notify"):
                orch_finish.finish_close(first, self.cfg, [], {"commit": None, "merged": False}, queued=queued)
            self.assertEqual(self.status(p, "P1"), "todo")
            with mock.patch.object(orch_finish, "notify"):
                out = orch_finish.finish_close(t, self.cfg, [], {"commit": None, "merged": False}, queued=queued)
            self.assertIn("P1 closed", "\n".join(out))
            self.assertEqual(self.status(p, "P1"), "done")

    def test_plan_step_closes_in_the_round_of_an_abandon(self):
        p = self.plan()
        self.end(self.task(p, "P1"))
        b = self.task(p, "P1")
        b.update(status="review")                       # no job to stop
        with mock.patch.object(orch_finish, "teardown", return_value=[]):
            self.assertIn("P1 closed", "\n".join(orch_finish.abandon_task(b, self.cfg, "not needed")))

    def test_plan_step_died_in_the_middle_is_finished(self):
        """A process killed after its claim, before or after the ledger took the step."""
        p = self.plan()
        t = self.end(self.task(p, "P1"))
        plan_rule._put(p, "P1", [t.id], "claimed")
        self.sweep()
        self.assertEqual(self.status(p, "P1"), "done")
        plan_rule._put(p, "P1", [t.id], "claimed")
        self.assertIn("P1 closed", "\n".join(self.sweep()))
        self.assertEqual(len(self.evidence(p)), 1)

    def test_plan_step_reopened_after_a_kill_stays_open(self):
        """The process died after the acceptance, before its record said so; then a person opened the step."""
        p = self.plan()
        self.end(self.task(p, "P1"))
        with mock.patch.object(plan_rule, "_end", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.sweep()
        self.assertEqual((self.status(p, "P1"), p.data["step_rule"]["P1"]["state"]), ("done", "claimed"))
        self.cc("reopen", p.id, "P1", "--note", "look at it again please", "--why", "the count is wrong")
        self.assertEqual((self.sweep(), self.sweep()), ([], []))
        self.assertEqual(self.status(p, "P1"), "in_progress")

    def test_plan_step_closes_when_the_task_that_opened_it_is_taken_out(self):
        p = self.plan()
        self.end(self.task(p, "P1"))
        self.sweep()
        b = self.task(p, "P1")
        self.assertEqual(self.status(p, "P1"), "in_progress")
        plan_ties.link_plan(p.id, "P1", b.id, clear=True)
        self.sweep()
        self.assertEqual(self.status(p, "P1"), "done")

    def test_plan_step_put_off_reopen_ends_with_its_last_open_task(self):
        """The reopen waits for the next tick (the plan was busy): it is for the open tasks that are still tied then."""
        p = self.plan()
        self.end(self.task(p, "P1"))
        self.sweep()
        with mock.patch.object(plan_ties, "_open_again", return_value=[]):
            b, c = self.task(p, "P1"), self.task(p, "P1")
        plan_ties.link_plan(p.id, "P1", b.id, clear=True)
        self.assertEqual(p.data["step_due"], ["P1"])                # c is open
        plan_ties.link_plan(p.id, "P1", c.id, clear=True)
        self.assertNotIn("step_due", p.data)
        self.assertEqual(self.sweep(), [])
        self.assertEqual(self.status(p, "P1"), "done")

    def test_plan_step_reopened_by_hand_stays_open_after_a_clear(self):
        p = self.plan()
        self.end(self.task(p, "P1"))
        b = self.end(self.task(p, "P1"))
        self.sweep()
        self.cc("reopen", p.id, "P1", "--note", "look at it again please", "--why", "the count is wrong")
        plan_ties.link_plan(p.id, "P1", b.id, clear=True)
        self.assertEqual(self.sweep(), [])
        self.assertEqual(self.status(p, "P1"), "in_progress")

    def test_plan_step_reopened_by_hand_stays_open_after_a_wrong_tie(self):
        """A task tied by mistake and taken out again ends nobody's reopen; one that stays tied does."""
        p = self.plan()
        self.end(self.task(p, "P1"))
        self.sweep()
        self.cc("reopen", p.id, "P1", "--note", "look at it again please", "--why", "the count is wrong")
        b, c = self.task(p, "P1"), self.task(p, "P1")
        for t in (b, c):
            plan_ties.link_plan(p.id, "P1", t.id, clear=True)
            self.sweep()
            self.assertEqual(self.status(p, "P1"), "in_progress")
        plan_ties.link_plan(p.id, "P1", self.end(b).id)             # tied anew, on purpose
        self.sweep()
        self.assertEqual(self.status(p, "P1"), "done")

    def test_plan_step_closed_again_by_hand_closes_after_a_wrong_tie(self):
        """`plan done` and `verify --accept` answer the reopen before them; a `plan done` that failed does not."""
        for close, want in (("plan done", "done"), ("verify", "done"), ("failed", "in_progress")):
            with self.subTest(close=close):
                p, cfg = self.plan(), config.load()
                self.end(self.task(p, "P1"))
                self.sweep()
                self.cc("reopen", p.id, "P1", "--note", "look at it again please", "--why", "the count is wrong")
                if close == "plan done":
                    plan_ties.plan_done(cfg, p.id, "P1", "counted it again by hand")
                elif close == "verify":
                    row = next(r for r in plan_ties.rows(cfg, p) if r["id"] == "P1")
                    self.assertTrue(plan_rule.settle(cfg, p, row, "counted", "counted", "counted")[0])
                    p.log_decision("verify", "P1", "", "counted it again by hand")      # as `ccbridge verify --accept` logs it
                else:
                    p.log_decision("plan done", "P1", "P1 stays open: its check is red", "counted it again by hand")
                b = self.task(p, "P1")
                self.sweep()
                self.assertEqual(self.status(p, "P1"), "in_progress")
                plan_ties.link_plan(p.id, "P1", b.id, clear=True)
                self.sweep()
                self.assertEqual(self.status(p, "P1"), want)

    def test_plan_step_opens_again_with_a_new_task(self):
        p = self.plan()
        self.end(self.task(p, "P1"))
        self.sweep()
        b = self.task()
        self.assertIn("opened again", plan_ties.link_plan(p.id, "P1", b.id))
        self.assertEqual(self.status(p, "P1"), "in_progress")
        self.assertIn("by rule: P1 opened again", self.decisions(p))
        self.assertEqual(self.sweep(), [])
        self.end(b)
        self.sweep()
        self.assertEqual(self.status(p, "P1"), "done")
        c = self.end(self.task())
        plan_ties.link_plan(p.id, "P1", c.id)           # finished already: nothing to open
        self.assertEqual(self.status(p, "P1"), "done")

    def test_plan_step_old_plans_close_at_the_first_tick(self):
        """A plan of before: one id as text, no field of the rule."""
        p, t, other = self.plan(), self.end(self.task()), self.end(self.task())
        t.update(plan=p.id)
        other.update(plan=p.id)
        p.update(links={"P1": t.id})
        self.sweep()
        self.assertEqual((self.status(p, "P1"), self.status(p, "P2")), ("done", "todo"))
        self.assertEqual(p.data["links"], {"P1": t.id})


class TestPlanStepsNotTooMuch(World):
    def test_plan_step_only_abandoned_tasks_stays_open(self):
        p = self.plan()
        for s in ("P1", "P2"):
            self.end(self.task(p, s), "abandoned")
        self.end(self.task(p, "P2"))
        self.sweep()
        self.assertEqual((self.status(p, "P1"), self.status(p, "P2")), ("todo", "done"))

    def test_plan_step_red_check_stays_open_and_is_said_once(self):
        p = self.plan()
        self.check(p, "P1", "echo three tests fail; exit 1")
        self.end(self.task(p, "P1"))
        self.assertIn("the check of P1 runs", "\n".join(self.sweep()))
        self.assertEqual(self.spawned, [p.id])
        self.sweep(own=True)
        self.assertNotEqual(self.status(p, "P1"), "done")
        item, = self.signals(p)
        self.assertIn("three tests fail", item["attention"])
        self.assertEqual((self.sweep(), self.sweep(own=True)), ([], []))
        self.assertEqual(self.signals(p), [item])
        self.assertEqual(self.decisions(p).count("by rule: P1 stays open"), 1)

    def test_plan_step_green_check_closes_it(self):
        p = self.plan()
        self.check(p, "P1", "echo forty passed")
        self.end(self.task(p, "P1"))
        self.sweep()
        self.assertEqual(self.status(p, "P1"), "todo")          # not in the round: its process does it
        self.sweep(own=True)
        self.assertEqual(self.status(p, "P1"), "done")
        self.assertIn("forty passed", self.evidence(p)[-1]["content"])

    def test_plan_step_check_runs_in_a_process_of_its_own(self):
        p = self.plan()
        self.check(p, "P1", "true")
        self.end(self.task(p, "P1"))
        plan_rule._spawn.side_effect = self.real_spawn
        self.assertIn("the check of P1 runs", "".join(self.sweep()))
        until, said = time.time() + 60, ""
        while not ('"lines"' in said or "refused:" in said) and time.time() < until:
            time.sleep(0.1)
            with open(p.p("step-checks.log")) as fh:
                said = fh.read()
        if "refused:" in said:                                      # this suite runs under a worker's job: its child is the worker's too
            self.assertIn("descends from a ccbridge job's runner", said)
            self.assertEqual(self.status(p, "P1"), "todo")
            self.assertEqual(plan_rule.main([p.id]), 0)
        self.assertEqual(self.status(p, "P1"), "done", said)
        self.assertIn("by rule: P1 closed", self.decisions(p))

    def test_plan_step_check_needs_the_merged_work_in_main(self):
        p = self.plan()
        self.check(p, "P1", "true")
        self.end(self.task(p, "P1"))
        git("checkout", "-q", "-b", "elsewhere", cwd=self.repo)
        self.assertIn("did not run", "\n".join(self.sweep()))
        self.assertEqual((self.sweep(), self.spawned), ([], []))
        self.assertEqual(self.status(p, "P1"), "todo")
        git("checkout", "-q", "main", cwd=self.repo)
        self.sweep()
        self.assertEqual(self.spawned, [p.id])

    def test_plan_step_unacknowledged_req_stays_open(self):
        p = self.plan()
        self.end(self.task(p, "P1", req="REQ-1"))
        req = {"id": "REQ-1", "status": "finished"}
        with mock.patch.object(plan_rule.eureka_store, "read_req", side_effect=lambda rid: req):
            self.sweep()
            self.assertEqual(self.status(p, "P1"), "todo")
            req["ack"] = {"task": "x"}
            self.sweep()
        self.assertEqual(self.status(p, "P1"), "done")

    def test_plan_step_closed_or_reopened_by_hand_is_left_reopened(self):
        p = self.plan()
        self.end(self.task(p, "P1"))
        self.sweep()
        self.cc("reopen", p.id, "P1", "--note", "look at it again please", "--why", "the count is wrong")
        self.sweep()
        self.assertEqual(self.status(p, "P1"), "in_progress")
        self.end(self.task(p, "P1"))                    # a new task: the rule again
        self.sweep()
        self.assertEqual(self.status(p, "P1"), "done")

    def test_plan_step_closed_or_reopened_by_hand_is_left_closed(self):
        p = self.plan(1)
        t = self.task(p, "P1")
        plan_rule.settle(self.cfg, p, self.problems(p)["P1"], "by hand", "looked", "ok")
        n = len(self.evidence(p))
        p.update(step_due=[])
        self.end(t)
        self.assertEqual(self.sweep(), [])
        self.assertEqual((self.status(p, "P1"), len(self.evidence(p))), ("done", n))

    def test_plan_step_abandoned_by_hand_stays(self):
        p = self.plan()
        self.end(self.task(p, "P1"))
        row = dict(self.problems(p)["P1"], status="abandoned")
        self.assertIsNone(plan_rule._close(self.cfg, p, row, False))
        self.assertEqual(self.evidence(p), [])

    def test_plan_step_unmerged_commit_keeps_it_open(self):
        """A worktree task made from a detached HEAD: its commit is on its own branch only."""
        p = self.plan()
        self.end(self.task(p, "P1"))
        t = self.end(self.task(p, "P1", worktree=True, base_branch=None, branch="ccbridge/x"), merged=False)
        self.assertIn(f"P1 stays open: {t.id}", "\n".join(self.sweep()))
        self.assertEqual((self.sweep(), self.status(p, "P1")), ([], "todo"))
        self.assertIn(f"plan done {p.id} P1", self.signals(p)[0]["attention"])
        self.cc("plan", "done", p.id, "P1", "--why", "merged by hand into main")
        self.assertEqual(self.status(p, "P1"), "done")
        self.assertIn("not merged", self.evidence(p)[-1]["content"])

    def test_plan_step_unmerged_commit_of_a_cut_off_finish_keeps_it_open(self):
        """The first finish died after its commit: the second one commits nothing, the commit is still merged nowhere."""
        git("checkout", "-q", "--detach", cwd=self.repo)
        head = git("rev-parse", "HEAD", cwd=self.repo).strip()
        wt, br = self.tmp / "cut", "ccbridge/cut"
        git("worktree", "add", "-q", "-b", br, str(wt), head, cwd=self.repo)
        p = self.plan()
        t = self.task(p, "P1", worktree=True, base_branch=None, base_commit=head, branch=br, workdir=str(wt))
        t.update(status="ended")
        (wt / "work.txt").write_text("the work\n")
        with mock.patch.object(orch_finish, "notify"), mock.patch.object(orch_finish, "teardown", return_value=[]):
            with mock.patch.object(orch_finish, "finish_close", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                orch_finish.finish_task(t, self.cfg, force=True)
            orch_finish.finish_task(t, self.cfg, force=True)
        self.assertEqual(t.data["commit"], git("rev-parse", br, cwd=self.repo).strip())
        self.sweep()
        self.assertEqual(self.status(p, "P1"), "todo")

    def test_plan_step_commit_in_the_checkout_closes_it(self):
        p = self.plan()
        self.end(self.task(p, "P1"), merged=False)
        self.sweep()
        self.assertEqual(self.status(p, "P1"), "done")

    def test_plan_step_pause_that_begins_meanwhile_holds_it(self):
        """`_held` is no at the start of the round and yes under the lock; then no for the first step and yes for the second."""
        p = self.plan()
        self.end(self.task(p, "P1", "P2"))
        with mock.patch.object(plan_rule, "_held", side_effect=[False, True]):
            self.assertEqual(self.sweep(), [])
        self.assertEqual(self.status(p, "P1"), "todo")
        with mock.patch.object(plan_rule, "_held", side_effect=[False, False, False] + [True] * 9):
            self.sweep()
        self.assertEqual((self.status(p, "P1"), self.status(p, "P2")), ("done", "todo"))
        self.sweep()
        self.assertEqual(self.status(p, "P2"), "done")

    def test_plan_step_left_alone_while_paused_orphan_or_elsewhere(self):
        p = self.plan()
        self.end(self.task(p, "P1"))
        for off in (mock.patch.object(pause, "peek", return_value={"by": "ve"}), mock.patch.object(stopall, "stopped", return_value=True),
                    mock.patch.object(orch_owner, "orphaned", return_value=(True, "its pane is gone")),
                    mock.patch.object(orch_person, "mine", return_value=False), mock.patch.object(plan_rule, "ledger_here", return_value=False)):
            with off:
                self.assertEqual(self.sweep(), [])
        with next_step.by_hand(p):                      # a command by hand is at the plan
            self.assertEqual(self.sweep(), [])
        self.assertEqual(self.status(p, "P1"), "todo")
        self.sweep()
        self.assertEqual(self.status(p, "P1"), "done")


class TestPlanStepsWithoutTask(World):
    def test_plan_step_without_a_task_closes_by_its_check(self):
        p = self.plan(3)
        self.check(p, "P3", "echo all measured")
        self.end(self.task(p, "P1"))
        self.end(self.task(p, "P2"))
        self.assertIn("the check of P3 runs", "\n".join(self.sweep()))
        self.assertEqual(self.status(p, "P3"), "todo")
        self.sweep(own=True)
        self.assertEqual(self.status(p, "P3"), "done")
        self.assertIn("all measured", self.evidence(p)[-1]["content"])
        self.assertIn("by rule: P3 closed", self.decisions(p))

    def test_plan_step_own_check_waits_for_the_other_steps(self):
        """A check that is green from the start does not close its step early."""
        p = self.plan(3)
        self.check(p, "P3", "true")
        self.assertEqual(self.sweep(own=True), [])
        a, b = self.task(p, "P1"), self.task(p, "P2")
        self.end(a)
        self.sweep(own=True)
        self.assertEqual((self.status(p, "P1"), self.status(p, "P3")), ("done", "todo"))
        self.end(b)
        self.sweep(own=True)
        self.assertEqual((self.status(p, "P2"), self.status(p, "P3")), ("done", "done"))

    def test_plan_step_red_own_check_is_said_once(self):
        """Once per run, and it runs again when a task of the plan has finished."""
        p = self.plan()
        self.check(p, "P2", "echo 7 of 9; test -e ready")
        self.end(self.task(p, "P1"))
        self.sweep()
        self.sweep(own=True)
        item, = self.signals(p)
        self.assertIn("7 of 9", item["attention"])
        self.assertEqual((self.sweep(), self.sweep(own=True)), ([], []))
        self.assertEqual((self.signals(p), self.spawned), ([item], [p.id]))
        (self.repo / "ready").write_text("")
        self.end(self.task(plan=p.id))                  # a task without a step counts too
        self.sweep()
        self.sweep(own=True)
        self.assertEqual((self.status(p, "P2"), self.spawned, self.signals(p)), ("done", [p.id] * 2, []))

    def test_plan_step_a_new_check_runs_without_a_new_task(self):
        p = self.plan()
        self.check(p, "P2", "false")
        self.end(self.task(p, "P1"))
        self.sweep(own=True)
        self.assertNotEqual(self.status(p, "P2"), "done")
        self.check(p, "P2", "true")
        plan_own.checked(p, "P2", [])                   # `problem set-verify`
        self.sweep(own=True)
        self.assertEqual(self.status(p, "P2"), "done")

    def test_plan_step_with_neither_is_named(self):
        p = self.plan(3)
        self.assertRegex(self.out, r"P1, P2, P3 have no check and no task yet.*ccbridge plan done")
        a = self.task(p, "P1")
        self.end(self.task(p, "P2"))
        self.sweep()
        self.assertEqual(self.signals(p), [])
        self.end(a)
        out = "\n".join(self.sweep())
        item, = self.signals(p)
        for text in (out, item["attention"]):
            self.assertRegex(text, r"P3 has no check and no task: `ccbridge plan done ")
        self.assertEqual((self.sweep(), self.signals(p)), ([], [item]))
        self.assertEqual(self.status(p, "P3"), "todo")
        self.assertIn("P3 has no check", self.cc("board").stdout)

    def test_plan_step_with_neither_waits_for_an_open_task(self):
        p = self.plan()
        self.end(self.task(p, "P1"))
        free = self.task(plan=p.id)
        self.sweep()
        self.assertEqual(self.signals(p), [])
        self.end(free, "abandoned")
        self.sweep()
        self.assertEqual(len(self.signals(p)), 1)


if __name__ == "__main__":
    unittest.main()

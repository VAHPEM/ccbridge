# -*- coding: utf-8 -*-
"""`req cancel` abandons the canceled REQ's own open `--req` tasks (job stopped first, worktree kept, a failure per task
reported while the cancel stands), and `tick` catches up on a REQ already canceled (older code, a failed abandon);
`--after` tasks, other REQs' tasks and REQs in any other state (or gone) are left alone. In-process `cli.main`
against the fake beacon (`test_eureka_tasks.EurekaBase`: scratch CCBRIDGE_HOME, real runner, real git)."""
import os
import sys
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_eureka_tasks import EurekaBase  # noqa: E402

from ccbridge import config, eureka_store as store, jobs, orch_finish, orch_reqclose, orchestrator, tasks  # noqa: E402


class CancelBase(EurekaBase):
    def req_task(self, rid, hold=False):
        """A `--req` task of `rid`; `hold`: its fake beacon session waits (a file never written) until stopped."""
        if hold:
            os.environ["FAKE_BEACON_WAIT_FILE"] = str(self.tmp / f"never-{time.monotonic_ns()}")
        try:
            self.new("--req", rid)
        finally:
            os.environ.pop("FAKE_BEACON_WAIT_FILE", None)
        t = self.newest()
        if not hold:
            self.wait_ended(t)
        return t

    def reload(self, t):
        return tasks.resolve(t.id)

    def assert_abandoned(self, t, rid, why):
        t = self.reload(t)
        self.assertEqual(t.status(), "abandoned")
        self.assertEqual(t.data["abandoned_why"], f"{rid} canceled: {why}")
        self.assertTrue(os.path.isdir(t.data["workdir"]), "abandon keeps the worktree")
        return t


class CancelTests(CancelBase):
    def test_cancel_abandons_own_open_task(self):
        rid = self.experiment()
        t = self.req_task(rid)
        self.assertNotIn(t.status(), tasks.FINAL)
        out = self.ok("req", "cancel", rid, "--why", "not needed any more")
        self.assertEqual(store.read_req(rid)["state"], "canceled")
        t = self.assert_abandoned(t, rid, "not needed any more")
        line = [ln for ln in out.splitlines() if f"task {t.id} abandoned" in ln]
        self.assertEqual(len(line), 1, out)
        self.assertIn(f"work kept in worktree {t.data['workdir']}", line[0])

    def test_cancel_stops_running_job_then_abandons(self):
        rid = self.experiment()
        t = self.req_task(rid, hold=True)
        self.assertEqual(t.status(), "running")
        job = t.last_job
        self.assertIn(job.status(), jobs.ACTIVE)
        order, real_stop = [], jobs.stop

        def stop(j, *a, **kw):
            order.append(("stop", self.reload(t).status()))
            return real_stop(j, *a, **kw)
        with mock.patch.object(jobs, "stop", stop):
            self.ok("req", "cancel", rid, "--why", "the question is moot")
        self.assertEqual(order, [("stop", "running")])      # stopped while still running, before the abandon
        self.assert_abandoned(t, rid, "the question is moot")
        self.assertNotIn(jobs.Job(job.id).status(), jobs.ACTIVE)

    def test_cancel_leaves_after_tasks_and_other_reqs(self):
        rid, other = self.experiment(), self.experiment(question="other?")
        mine, theirs = self.req_task(rid), self.req_task(other)
        self.new("--after", rid)
        after = self.newest()
        self.assertEqual(after.status(), "waiting_req")
        before = (self.reload(theirs).status(), self.reload(after).status())
        self.ok("req", "cancel", rid, "--why", "not needed any more")
        self.assert_abandoned(mine, rid, "not needed any more")
        self.assertEqual((self.reload(theirs).status(), self.reload(after).status()), before)
        self.assertNotIn("abandoned_why", self.reload(after).data)
        self.assertNotIn("abandoned_why", self.reload(theirs).data)

    def test_cancel_reports_abandon_failure_and_still_cancels(self):
        rid = self.experiment()
        a, b = self.req_task(rid), self.req_task(rid)
        real = orchestrator.abandon_task

        def flaky(t, cfg, why):
            if t.id == a.id:
                raise orchestrator.OrchestratorError("disk on fire")
            return real(t, cfg, why)
        with mock.patch.object(orchestrator, "abandon_task", flaky):
            code, out, err = self.run_cli("req", "cancel", rid, "--why", "not needed any more")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(store.read_req(rid)["state"], "canceled")
        self.assertIn(f"task {a.id} of {rid} NOT abandoned: disk on fire", out)
        self.assertNotIn(self.reload(a).status(), tasks.FINAL)
        self.assert_abandoned(b, rid, "not needed any more")

    def test_concurrent_cancel_and_tick_abandon_once(self):
        """A tick / watch round inside the cancel's slow jobs.stop finds the task claimed and leaves it alone."""
        rid = self.experiment()
        t = self.req_task(rid, hold=True)
        self.assertEqual(t.status(), "running")
        real_stop, real_teardown = jobs.stop, orch_finish.teardown
        calls = {"stop": 0, "teardown": 0, "tick": None}

        def stop(j, *a, **kw):
            calls["stop"] += 1
            if calls["tick"] is None:
                calls["tick"] = orchestrator.abandon_canceled_reqs(config.load())
            return real_stop(j, *a, **kw)

        def teardown(cfg, task):
            calls["teardown"] += task.id == t.id
            return real_teardown(cfg, task)
        with mock.patch.object(jobs, "stop", stop), mock.patch.object(orch_finish, "teardown", teardown):
            out = self.ok("req", "cancel", rid, "--why", "moot")
        self.assertEqual((calls["stop"], calls["teardown"]), (1, 1), calls)
        self.assertEqual(calls["tick"], [], "the concurrent round skips the claimed task")
        self.assertEqual(len([ln for ln in out.splitlines() if f"task {t.id} abandoned" in ln]), 1, out)
        t = self.assert_abandoned(t, rid, "moot")
        self.assertEqual(t.p("progress.md").read_text().count("abandoned:"), 1)

    def test_failed_abandon_releases_claim_for_retry(self):
        """The task is claimed while its abandon runs; a failure releases the claim so the next tick retries;
        a crashed holder's claim (dead pid, or too old) never blocks."""
        rid = self.experiment()
        t = self.req_task(rid)
        seen = {}

        def failing(task, cfg, why):
            seen["claim"] = self.reload(task).data.get(orch_reqclose.CLAIM)
            with mock.patch.object(orchestrator, "abandon_task", side_effect=AssertionError("claimed task taken")):
                seen["nested"] = orchestrator.abandon_canceled_reqs(cfg)
            raise orchestrator.OrchestratorError("disk on fire")
        with mock.patch.object(orchestrator, "abandon_task", failing):
            code, out, err = self.run_cli("req", "cancel", rid, "--why", "moot")
        self.assertEqual(code, 0, out + err)
        self.assertIn(f"task {t.id} of {rid} NOT abandoned: disk on fire", out)
        self.assertEqual((seen["claim"] or {}).get("pid"), os.getpid(), seen)
        self.assertEqual(seen["nested"], [])
        self.assertNotIn(orch_reqclose.CLAIM, self.reload(t).data, "a failed abandon releases its claim")
        # a crashed holder: dead pid -> the tick retries at once
        dead = 2 ** 22 + 12345
        t.update(**{orch_reqclose.CLAIM: {"pid": dead, "ts": time.time()}})
        self.assertIn(f"task {t.id} abandoned", self.tick_out())
        self.assert_abandoned(t, rid, "moot")

    def test_stale_claim_by_live_pid_expires(self):
        rid = self.experiment()
        t = self.req_task(rid)
        store.transition(rid, "canceled", "factory", "moot")
        t.update(**{orch_reqclose.CLAIM: {"pid": os.getpid(), "ts": time.time()}})
        self.assertNotIn(f"task {t.id} abandoned", self.tick_out())      # a live claim blocks
        self.assertNotIn(self.reload(t).status(), tasks.FINAL)
        t.update(**{orch_reqclose.CLAIM: {"pid": os.getpid(), "ts": time.time() - orch_reqclose.CLAIM_MAX_AGE - 1}})
        self.assertIn(f"task {t.id} abandoned", self.tick_out())          # an old one does not
        self.assert_abandoned(t, rid, "moot")


class TickTests(CancelBase):
    def cancel_old_way(self, rid, why):
        """A REQ canceled without abandoning its tasks (older code): the transition alone."""
        store.transition(rid, "canceled", "factory", why)

    def test_tick_abandons_open_tasks_of_canceled_req(self):
        rid = self.experiment()
        t = self.req_task(rid)
        self.cancel_old_way(rid, "canceled by older code")
        out = self.tick_out()
        t = self.assert_abandoned(t, rid, "canceled by older code")
        self.assertIn(f"task {t.id} abandoned", out)
        finished = t.data["finished"]
        with mock.patch.object(orchestrator, "abandon_task", side_effect=AssertionError("abandoned twice")) as ab:
            out2 = self.tick_out()                      # idempotent: nothing left to do
        ab.assert_not_called()
        self.assertNotIn(f"task {t.id} abandoned", out2)
        self.assertEqual(self.reload(t).data["finished"], finished)

    def test_tick_ignores_completed_failed_and_gone_reqs(self):
        done, failed, gone, rejected, canceled = (self.experiment(question=q) for q in ("a?", "b?", "c?", "d?", "e?"))
        ts = {rid: self.req_task(rid) for rid in (done, failed, gone, rejected)}
        control = self.req_task(canceled)               # the same tick does abandon a canceled REQ's task
        self.cancel_old_way(canceled, "the control")
        store.update_req(done, lambda d: d.update(state="completed"))
        store.transition(failed, "failed", "eureka", "it broke")
        store.update_req(rejected, lambda d: d.update(state="rejected"))
        before = {rid: self.reload(t).status() for rid, t in ts.items()}
        real_read = store.read_req

        def read(rid, *a, **kw):
            if rid == gone:
                raise LookupError(f"{rid} deleted")
            return real_read(rid, *a, **kw)
        with mock.patch.object(store, "read_req", read):
            self.tick_out()
        after = {rid: self.reload(t).status() for rid, t in ts.items()}
        self.assertEqual(after, before)
        self.assertTrue(all(s not in tasks.FINAL for s in after.values()), after)
        self.assert_abandoned(control, canceled, "the control")

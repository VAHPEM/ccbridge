# -*- coding: utf-8 -*-
"""API billing with config `store` on: the jobs of the day are rows (`apiday.of_days`), and a runner may not write its task, so `tick` queues
one whose job reached its ceiling (`apiday.look`). A fake key reader and a fake claude: no real key, no API call."""
import signal
import subprocess
import time
from unittest import mock

import store_both
import test_api_share_limit
import test_ccbridge

from ccbridge import apiday, billing, config, jobs, orch_board, proctree, store, tasks


class TestApiStoreCeiling(store_both.StoreOn, test_api_share_limit.Ceiling):
    pass


class TestApiStoreDay(store_both.StoreOn, test_ccbridge.Base):
    def job(self, status="running", task=None, cwd="x", **meta):
        j = jobs.new_job("x", "claude", cwd=str(self.tmp / cwd), task=task, **dict(
            {"billing": "api", "api_day": apiday.today(), "api_reserved_usd": 10}, **meta))
        j.child_pid = 999999999
        j.update(status=status, runner_pid=999999999, created_ts=1)
        return j

    def usd(self):
        return round(sum(apiday.held(config.load(), j, m) for _, j, m in apiday.of_days((apiday.today(),))), 2)

    def test_api_day_limit_store_counts_every_job(self):
        self.assertEqual(self.usd(), 0)
        self.job("done", cwd="a", api_usd=4.0)
        self.job("done", cwd="b", api_usd=7.0, billing="subscription")
        self.job("done", cwd="c", api_usd=9.0, api_day="20201231")
        t = tasks.new_task("t", repo=str(self.project), mode="beacon", workdir=str(self.project))
        self.job("done", cwd="d", task=t.id, api_usd=3.0)
        self.assertEqual(self.usd(), 7.0)
        with mock.patch.object(jobs, "all_jobs", return_value=[]):      # what no list shows was paid all the same
            self.assertEqual(self.usd(), 7.0)
        self.job(cwd="e")                                               # lost, its cost unknown: the whole ceiling
        self.assertEqual(self.usd(), 17.0)
        self.assertEqual([r[1:] for r in billing.spend(1)], [(3, 7.0)])

    def test_api_job_ceiling_store_runner_died(self):
        """Also one that another job's start in its tree has marked lost. Never one of another machine."""
        for mark in (None, "lost"):
            kid = subprocess.Popen(["sleep", "60"], start_new_session=True)
            self.addCleanup(kid.wait)
            self.addCleanup(kid.kill)
            j = self.job(cwd=f"k{mark}", kill_tag=proctree.new_tag(), child_start=jobs.proc_start(kid.pid))
            j.child_pid = kid.pid
            if mark:
                j.update(status=mark)
            self.assertEqual(j.status(), "lost")
            with mock.patch.object(jobs._store(), "elsewhere", return_value=True):
                self.assertEqual(apiday.end_orphans(), [])
            self.assertIsNone(kid.poll())
            orch_board.tick_items(config.load(), window=False, only=lambda t: False)
            self.assertEqual(kid.wait(10), -signal.SIGINT)
            self.assertTrue(j.meta["api_orphan"])
            self.assertEqual(apiday.look(), [])

    def test_api_job_ceiling_store_another_persons_task_is_left(self):
        t = tasks.new_task("t", repo=str(self.project), mode="beacon", workdir=str(self.project), billing="api")
        j = self.job("ended", task=t.id, api_ceiling=True)
        t.add_job(j)
        t.update(status="active")
        with mock.patch("ccbridge.orch_person.mine", return_value=False):
            self.assertEqual(apiday.look(), [])
        self.assertEqual((t.data["status"], j.meta.get("api_went_on")), ("active", None))
        self.assertEqual(len(apiday.look()), 1)
        self.assertEqual((t.status(), t.data["billing"]), ("queued", "subscription"))
        self.assertIn("billing=subscription", t.read("decisions.md"))
        t.update(status="needs_orchestrator")               # somebody took it from the queue: once per job
        self.assertEqual(apiday.look(), [])

    def test_api_job_ceiling_store_away_blinds_no_look(self):
        """The guard asks the store nothing that it needs an answer to."""
        j = self.job(session_id="s1", started_ts=time.time())
        g = apiday.Guard(j, {}, mock.Mock(poll=mock.Mock(side_effect=[None, None, 0])))
        with mock.patch.object(apiday, "LOOK_EVERY_S", 0.001), mock.patch.object(g, "_end") as end, \
                mock.patch.object(apiday, "BLIND_LOOKS", 1), mock.patch.object(jobs._store(), "metas", side_effect=store.Down("away")):
            g._run()
        end.assert_not_called()

    def test_api_share_store_pane_needs_the_whole_share(self):
        for cfg, want in (({"api_billing": True}, "api"), ({"api_billing": True, "api_share": 50}, "subscription"),
                          ({"api_billing": True, "api_day_usd_max": 0}, "subscription")):
            self.assertEqual(billing.eureka_billing(str(self.project), 7, dict(config.load(), **cfg)), want)

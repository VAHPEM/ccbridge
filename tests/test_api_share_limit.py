# -*- coding: utf-8 -*-
"""The share of the API and its limits (`ccbridge/apiday.py`): `api_share` (who bills the API, chosen once),
`api_day_limit` (the reservation of a job, its real cost, lost jobs, midnight), `api_job_ceiling` (the guard, the task goes
on with the subscription), `api_usage_limit_wait` (an API task starts past the subscription's wall). A fake key reader and
a fake claude: no real key, no API call."""
import json
import os
import signal
import subprocess
import sys
import time
import unittest
from unittest import mock

from model_args import GIVEN
from test_api_billing import ChoiceBase, fake_security
from ccbridge import (apiday, billing, config, jobs, localmodel, orch_board, orch_merge, orch_tasks, pause_step, proctree,
                      tasks)
from test_ccbridge import DETACH, Base as RunBase

USAGE = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}


class Share(ChoiceBase):
    def picks(self, n, **d):
        return [apiday.with_share(config.load(), None, **d).get("billing") for _ in range(n)]

    def test_api_share_half(self):
        self.config(api_billing=True, api_share=50)
        self.assertEqual(self.picks(6), ["subscription", "api"] * 3)
        self.assertEqual(apiday.with_share(config.load(), {"small": 1}),
                         {"small": 1, "billing": "subscription", "billing_why": "share"})

    def test_api_share_other_shares_never_go_over(self):
        for share, want in ((0, 0), (100, 20), (25, 5), (33, 6)):
            (self.home / "api_share.json").unlink(missing_ok=True)
            self.config(api_billing=True, api_share=share)
            got = self.picks(20)
            self.assertEqual(got.count("api"), want, share)
            for i in range(1, 21):
                self.assertLessEqual(100 * got[:i].count("api"), share * i)

    def test_api_share_zero(self):
        self.config(api_billing=True, api_share=0)
        self.assertEqual(self.picks(3), ["subscription"] * 3)
        self.assertEqual(billing.with_chrome(config.load(), {})["billing"], "subscription")     # nor a single job
        m = self.task_job(self.task(**apiday.with_share(config.load(), None))).meta
        self.assertEqual((m["billing"], m["billing_why"]), ("subscription", "share"))

    def test_api_share_begins_anew_each_day_and_survives_a_broken_file(self):
        self.config(api_billing=True, api_share=50)
        with mock.patch.object(apiday, "today", return_value="20261224"):
            self.assertEqual(self.picks(1), ["subscription"])
        self.assertEqual(self.picks(2), ["subscription", "api"])
        (self.home / "api_share.json").write_text('{"day": "%s", "tasks": 1, "api": 7}' % apiday.today())
        self.assertEqual(self.picks(2), ["subscription", "api"])

    def test_api_share_named_not_counted(self):
        self.config(api_billing=True, api_share=50)
        self.picks(1)
        for named in ("api", "subscription"):
            self.assertEqual(apiday.with_share(config.load(), {"billing": named}), {"billing": named})
        self.assertEqual(self.picks(1), ["api"])                    # the second that counts

    def test_api_share_not_eligible_stays_on_the_subscription(self):
        self.config(api_billing=True, api_share=50)
        self.picks(1)
        lab = self.task(allow_labhand=True)
        cfg = config.load()
        for d in ({"mast": {"policy": "p"}}, {"allow_labhand": True}, {"holds": ["kali"]}, {"want_chrome": True},
                  {"model": "local"}, {"review_of": lab.id}, {"review_of": "no-such-task"}):
            self.assertEqual(apiday.with_share(cfg, None, **d), {}, d)
            self.assertNotEqual(billing.with_chrome(cfg, dict(d, workdir="w"))["billing"], "api", d)
            self.assertNotEqual(billing.with_chrome(dict(cfg, api_share=100), dict(d, workdir="w"))["billing"], "api", d)
        self.assertEqual(apiday.with_share(dict(cfg, worker_chrome=True), None), {})
        self.assertEqual(apiday.with_share(dict(cfg, api_billing=False), None), {})
        self.assertEqual(apiday.with_share(cfg, None, review_of=self.task().id)["billing"], "api")      # a review counts

    def test_api_share_sticky(self):
        self.config(api_billing=True, api_share=50)
        sub, api = (self.task(**apiday.with_share(config.load(), None)) for _ in range(2))
        self.config(api_billing=True, api_share=0)                  # changed later: the choice stays
        for t, want in ((sub, "subscription"), (api, "api")):
            for _ in range(2):
                m = self.task_job(t).meta
                self.assertEqual((m["billing"], m["billing_why"]), (want, "share"))
        self.config(api_billing=False)                              # the switch ends what the share began
        self.assertEqual(self.task_job(api).meta["billing_why"], apiday.OFF)
        self.assertIn("billing", billing.task_set(api, "api"))      # named now
        m = self.task_job(api).meta
        self.assertEqual((m["billing"], m["billing_why"]), ("api", "task"))

    def test_api_share_below_100_work_without_a_choice_stays(self):
        repo = self.tmp.name
        for share, limit, want in ((100, 50, "api"), (99, 50, "subscription"), (100, 0, "subscription")):
            self.config(api_billing=True, api_share=share, api_day_usd_max=limit)
            cfg = config.load()
            self.assertEqual(billing.eureka_billing(repo, 7, cfg), want)
            self.assertEqual(billing.with_chrome(cfg, {})["billing"], want)
        self.config(api_billing=True, api_share=50)
        billing.eureka_set(repo, 7, "api")
        self.assertEqual(billing.eureka_billing(repo, 7, config.load()), "api")         # the pane's own choice

    def api_share_task_may_go_local(self):
        self.config(api_billing=True, api_share=100, support_model_url="http://127.0.0.1:9", support_model_name="m")
        cfg = config.load()
        picked = self.task(**apiday.with_share(cfg, None))
        self.assertEqual(picked.data["billing"], "api")
        localmodel.change(picked, cfg, "local")                     # nobody named --billing: not refused
        with self.assertRaises(localmodel.Refused):
            localmodel.change(self.task(billing="api"), cfg, "local")
        with self.assertRaises(localmodel.Refused):
            localmodel.change(picked, cfg, "local", choice="api")

    def test_api_share_config_refuses_nonsense(self):
        for bad in ({"api_share": 101}, {"api_share": True}, {"api_share": 1.5}, {"api_day_usd_max": -1},
                    {"api_day_usd_max": "5"}, {"api_job_usd_max": 0}, {"api_job_usd_max": True}):
            self.config(**bad)
            with self.assertRaises(SystemExit, msg=bad):
                config.load()
        self.config()
        cfg = config.load()
        self.assertEqual((cfg["api_share"], cfg["api_day_usd_max"], cfg["api_job_usd_max"]), (100, 50, 10))


class ShareNewTask(RunBase):
    def test_api_share_create_task_writes_the_choice(self):
        env = dict(self.env, **{billing.TEST_SECURITY: fake_security(self.tmp)})
        self.home.mkdir(exist_ok=True)
        (self.home / "config.json").write_text(json.dumps({"api_billing": True, "api_share": 50}))
        with mock.patch.dict(os.environ, env), mock.patch.object(orch_tasks, "refuse_inside_worker"):
            got = [orch_tasks.create_task(config.load(), str(self.project), f"t{i}", "spec", "- [ ] x", start=False,
                                          extra=x)[0].data for i, x in enumerate((None, {"billing": "api"}, None, None))]
        self.assertEqual([(d["billing"], d.get("billing_why")) for d in got],
                         [("subscription", "share"), ("api", None), ("api", "share"), ("subscription", "share")])

    def api_share_failed_creation_gives_its_place_back(self):
        self.home.mkdir(exist_ok=True)
        (self.tmp / "a-file").write_text("")
        for a in (["init", "-q"], ["-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "x"]):
            subprocess.run(["git", *a], cwd=self.project, check=True)
        env, got = dict(self.env, **{billing.TEST_SECURITY: fake_security(self.tmp)}), []
        with mock.patch.dict(os.environ, env), mock.patch.object(orch_tasks, "refuse_inside_worker"):
            for i, where in enumerate(("a-file", "wt") * 3):            # the worktree cannot be made; then the retry
                (self.home / "config.json").write_text(json.dumps({"api_billing": True, "api_share": 50,
                                                                   "worktrees_dir": str(self.tmp / where)}))
                try:
                    got.append(orch_tasks.create_task(config.load(), str(self.project), f"t{i}", "spec", "- [ ] x",
                                                      worktree_mode="yes", start=False)[0].data["billing"])
                except (orch_tasks.OperationFailed, OSError):
                    self.assertEqual(where, "a-file")
            count = jobs.read_json(config.home() / "api_share.json")
        self.assertEqual(got, ["subscription", "api", "subscription"])
        self.assertEqual((count["tasks"], count["api"]), (3, 1))


class DayLimit(ChoiceBase):
    def api_job(self, usd=None, status="done", **meta):
        """An API job of today that ended; `usd`: what its result says."""
        job = jobs.new_job("x", "claude", cwd=self.tmp.name, **dict({"billing": "api", "api_day": apiday.today(),
                                                                       "api_reserved_usd": 10}, **meta))
        job.p("child.pid").write_text("999999999\n")
        job.update(status=status)
        if usd is not None:
            jobs.write_json(job.p("result.json"), {"status": status, "cost_usd": usd})
        return job

    def next(self):
        m = self.task_job(self.task(billing="api")).meta
        return m["billing"], m["billing_why"]

    def test_api_day_limit_reserves_the_ceiling(self):
        self.config(api_day_usd_max=30, api_job_usd_max=10)
        got = [self.next() for _ in range(4)]           # each still starting: its whole ceiling is held
        self.assertEqual(got, [("api", "task")] * 3 + [("subscription", apiday.FULL)])
        self.assertEqual(apiday.FULL, "day limit reached: subscription")

    def test_api_day_limit_real_cost_replaces_the_reservation(self):
        self.config(api_day_usd_max=20, api_job_usd_max=10)
        a, b = self.api_job(status="running", runner_pid=os.getpid()), self.api_job(4.0)
        with mock.patch.object(jobs, "pid_alive", return_value=True):
            self.assertIsNone(apiday.reserve(config.load()))        # 10 held + 4 spent + 10
        jobs.write_json(a.p("result.json"), {"cost_usd": 6.0})
        a.update(status="done", **apiday.closing(a, {"cost_usd": 6.0}))
        self.assertEqual(a.meta["api_usd"], 6.0)
        self.assertIsNotNone(apiday.reserve(config.load()))         # 6 + 4 + 10 fits exactly
        b.update(api_usd=4.01)
        self.assertIsNone(apiday.reserve(config.load()))

    def test_api_day_limit_lost_job(self):
        self.config(api_day_usd_max=20, api_job_usd_max=10)
        cfg, job = config.load(), self.api_job(status="running", created_ts=1)
        jobs.write_json(job.p("meta.json"), dict(job.meta, created_ts=1))
        self.assertEqual(job.status(), "lost")
        self.assertEqual(apiday.held(cfg, job, job.meta), 10)       # nothing known: all of it
        job.update(api_live_usd=3.0)
        self.assertEqual(apiday.held(cfg, job, job.meta), 3.0)      # what the guard last saw
        usage = {"usd": 5.0, "usd_by_session": {"s": 5.0}, "usd_own_by_session": {"s": 5.0}}
        with mock.patch.object(apiday.jobtokens, "of_job", return_value=usage):
            self.assertEqual(apiday.held(cfg, job, job.meta), 5.0)  # the larger
            with mock.patch.object(jobs, "pid_alive", side_effect=lambda pid, **k: pid == 999999999):
                self.assertEqual(apiday.held(cfg, job, job.meta), 10)   # its child still works
        killed = self.api_job(status="stopped")
        self.assertEqual(apiday.held(cfg, killed, killed.meta), 10)     # killed, cost unknown
        self.assertEqual(apiday.closing(killed, {}), {"api_usd": 10.0})
        never = self.api_job(status="failed")
        never.p("child.pid").unlink()
        self.assertEqual(apiday.held(cfg, never, never.meta), 0.0)      # its Claude Code never started

    def test_api_day_limit_midnight(self):
        self.config(api_day_usd_max=10, api_job_usd_max=10)
        self.api_job(status="running", api_day="20201231", runner_pid=os.getpid())     # began yesterday, still runs
        self.assertIsNotNone(apiday.reserve(config.load()))
        self.api_job(1.0)
        self.assertIsNone(apiday.reserve(config.load()))
        with mock.patch.object(apiday, "today", return_value="20991231"):
            self.assertEqual(apiday.reserve(config.load())["api_day"], "20991231")      # a new day, new room

    def test_api_day_limit_zero(self):
        self.config(api_billing=True, api_day_usd_max=0)
        self.assertEqual(self.next(), ("subscription", apiday.FULL))
        billing.eureka_set(self.tmp.name, 7, "api")
        self.assertEqual(billing.eureka_billing(self.tmp.name, 7, config.load()), "subscription")

    def test_api_day_limit_a_missing_key_gives_the_room_back(self):
        self.config(api_day_usd_max=10, api_job_usd_max=10)
        job = self.task_job(self.task(billing="api"))
        self.assertIsNone(apiday.reserve(config.load()))
        with mock.patch.object(billing, "read_key", return_value=None):
            billing.helper_meta(job, job.meta, {})
        self.assertIsNotNone(apiday.reserve(config.load()))

    def test_api_day_limit_cost_leaves_out_earlier_jobs_and_prices_an_unknown_model(self):
        job = self.api_job()
        u = {"usd": 9.0, "usd_by_session": {"s": 9.0}, "usd_own_by_session": {"s": 2.0}, "input": 0, "cache_read": 0,
             "cache_write": 0, "output": 1000000}
        with mock.patch.object(apiday.jobtokens, "_prior", return_value={"s": (6.5, None, {})}):
            self.assertEqual(apiday.cost(job, {}, u), 2.5)
            self.assertGreaterEqual(apiday.cost(job, {}, dict(u, usd_note="no price for x")), 50.0)

    def test_api_day_limit_shown_on_the_board(self):
        self.config(api_billing=True, api_share=50)
        self.api_job(1.5)
        self.assertIn("API billing on", billing.line(config.load()))
        self.assertIn("· 50 % of new tasks · today 1 API job(s) $1.50 of $50", billing.line(config.load()))
        self.assertEqual(billing.board(config.load()), {"on": True, "today_jobs": 1, "today_usd": 1.5, "share": 50,
                                                        "limit": 50})


class DayLimitRace(RunBase):
    def test_api_day_limit_two_starts_at_once_take_one_room(self):
        self.home.mkdir(exist_ok=True)
        (self.home / "config.json").write_text(json.dumps({"api_day_usd_max": 10, "api_job_usd_max": 10}))
        env = dict(self.env, **{billing.TEST_SECURITY: fake_security(self.tmp)})
        ps = []
        for i in range(4):
            (self.tmp / f"p{i}").mkdir()
            ps.append(subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", "run", *GIVEN, "--cwd", str(self.tmp / f"p{i}"),
                                        "--prompt", "SLEEP60", "--billing", "api"], env=env, cwd=str(self.tmp),
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
        outs = [p.communicate(timeout=120)[0] for p in ps]
        got = sorted((j.meta["billing"], j.meta["billing_why"]) for j in jobs.all_jobs())
        self.assertEqual(got, [("api", "job")] + [("subscription", apiday.FULL)] * 3, outs)


FAKE = '''#!{py}
import json, signal, sys, time
hit = []
signal.signal(signal.SIGINT, lambda *a: hit.append(1))
def emit(e): print(json.dumps(e), flush=True)
emit({{"type": "system", "subtype": "init", "session_id": "s1", "model": "claude-opus-5-6"}})
emit({{"type": "assistant", "session_id": "s1", "parent_tool_use_id": None, "message": {{"id": "m1",
      "model": "claude-opus-5-6", "content": [], "usage": {usage}}}}})
end = time.time() + 60
while time.time() < end and not hit:
    time.sleep(0.05)
emit({{"type": "result", "subtype": "error_during_execution", "is_error": True, "session_id": "s1", "total_cost_usd": 2.0}})
sys.exit(1)
'''


class Ceiling(RunBase):
    def ran(self, usd_max):
        """A task whose API job spends $2 (100,000 output tokens) and then works on; -> (task, job) after its end."""
        self.fake.write_text(FAKE.format(py=sys.executable, usage=json.dumps(dict(USAGE, output_tokens=100000))))
        self.home.mkdir(exist_ok=True)
        conf = self.home / "config.json"
        conf.write_text(json.dumps(dict(json.loads(conf.read_text()) if conf.exists() else {}, api_job_usd_max=usd_max)))
        t = tasks.new_task("t", repo=str(self.project), mode="beacon", workdir=str(self.project), billing="api",
                           worktree=True, beacon_run=str(self.tmp / "runs" / "r"))
        job = jobs.new_job("t", "claude", cwd=str(self.project), task=t.id, claude=str(self.fake), session_id="s1",
                           permission_mode="auto", billing="api", billing_why="task", api_day=apiday.today(),
                           api_reserved_usd=usd_max)
        job.p("brief.md").write_text("x")
        t.add_job(job)
        t.update(status="active")
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(self.tmp / "cc"), **{billing.TEST_SECURITY: fake_security(self.tmp)})
        if not tasks.on():
            subprocess.run([*DETACH, sys.executable, "-m", "ccbridge", "_runner", str(job.dir)], env=env, timeout=100, check=True,
                           cwd=str(self.tmp))
            return t, job
        with mock.patch.dict(os.environ, env):
            pid, end = jobs.spawn_runner(job), time.time() + 50         # store on: the row must name its runner
        while time.time() < end and jobs.pid_alive(pid, fresh=True):
            time.sleep(0.1)
        return t, job

    def test_api_job_ceiling_goes_on_once(self):
        t0 = time.time()
        t, job = self.ran(1.0)
        self.assertLess(time.time() - t0, 45)                       # the guard, not the fake's own end
        r = job.result
        self.assertEqual((job.status(), r["status"], r["api_ceiling"]), ("ended", "ended", True))
        self.assertIn("API ceiling of $1", r["why"])
        self.assertEqual((job.meta["api_usd"], job.meta["api_live_usd"]), (2.0, 2.0))
        if tasks.on():                                              # its runner may not write the task: `tick` does
            self.assertEqual(t.data["status"], "active")
            self.assertEqual([ln.split(":")[0] for ln in apiday.look()], [f"queued {t.id}"])
        d = t.data
        self.assertEqual((t.status(), d["billing"], d["billing_why"]), ("queued", "subscription", apiday.CEILING))
        self.assertIn("goes on with the subscription", d["queued_reason"])
        self.assertEqual((d["workdir"], d["beacon_run"]), (str(self.project), str(self.tmp / "runs" / "r")))
        self.assertIn("billing=subscription", t.read("decisions.md"))
        with mock.patch.dict(os.environ, self.env):
            m = billing.with_chrome(config.load(), d)
            self.assertEqual((m["billing"], m["billing_why"]), ("subscription", apiday.CEILING))
        t.update(status="active", jobs=d["jobs"] + ["later"])       # it went on: the old end never queues it again
        apiday.go_on(job, r)
        self.assertEqual(apiday.look(), [])
        self.assertEqual(t.data["status"], "active")

    def test_api_job_ceiling_a_person_who_stops_it_stops_the_task(self):
        job = jobs.new_job("t", "claude", cwd=str(self.project), billing="api")
        g = apiday.Guard(job, {}, mock.Mock())
        g.why = "x"
        self.assertEqual(apiday.finish(job, "stopped", {}, g)[0], "ended")
        self.assertEqual(apiday.finish(job, "done", {}, g), ("done", {}))       # it was through before the signal
        job.ask_stop()
        self.assertEqual(apiday.finish(job, "stopped", {}, g), ("stopped", {}))

    def test_api_job_ceiling_an_unreadable_cost_ends_the_job(self):
        job = jobs.new_job("t", "claude", cwd=str(self.project), billing="api")
        g = apiday.Guard(job, {}, mock.Mock(poll=lambda: None))
        with mock.patch.object(apiday, "LOOK_EVERY_S", 0.01), mock.patch.object(g, "_end") as end, \
                mock.patch.object(apiday.jobtokens, "measure", side_effect=OSError("gone")):
            g._run()
        self.assertIn("could not be read", end.call_args.args[0])
        with mock.patch.object(apiday, "LOOK_EVERY_S", 0.001), mock.patch.object(g, "_end") as end, \
                mock.patch.object(apiday.jobtokens, "measure", return_value=None) as look:
            g._run()                                                # no usage at all, long after the first answer
        self.assertEqual((end.call_count, look.call_count), (1, apiday.NONE_LOOKS))
        job.update(billing="subscription")
        self.assertIsNone(apiday.guard(job, {}, mock.Mock()))


class RunnerDied(ChoiceBase):
    def child(self, *argv):
        p = subprocess.Popen(argv or ["sleep", "60"], start_new_session=True)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def orphan(self, pid, **meta):
        job = jobs.new_job("x", "claude", cwd=self.tmp.name, billing="api", api_day=apiday.today(), api_reserved_usd=3)
        job.p("child.pid").write_text(f"{pid}\n")
        job.update(**dict({"status": "running", "runner_pid": 999999999, "created_ts": 1, "kill_tag": proctree.new_tag(),
                           "child_start": jobs.proc_start(pid)}, **meta))
        self.assertEqual(job.status(), "lost")
        return job

    def api_job_ceiling_runner_died(self):
        """The next job that asks for room, and `tick`, end the child."""
        self.config(api_day_usd_max=4, api_job_usd_max=3)
        for look in (lambda: self.task_job(self.task(billing="api")),
                     lambda: orch_board.tick_items(config.load(), window=False, only=lambda t: False)):
            kid = self.child()
            job = self.orphan(kid.pid)
            look()
            self.assertEqual(kid.wait(10), -signal.SIGINT)
            self.assertTrue(job.meta["api_orphan"])
            self.assertIn("its runner had died", job.p("runner.log").read_text())
        self.assertEqual(apiday.end_orphans(), [])                  # once per job

    def test_api_job_ceiling_runner_died_a_deaf_child_is_killed(self):
        kid = self.child("sh", "-c", "trap '' INT; while :; do sleep 0.1; done")
        time.sleep(0.5)
        with mock.patch.object(apiday, "ORPHAN_SOFT_S", 0.5):
            self.orphan(kid.pid)
            self.assertIn("ended API job", "".join(apiday.end_orphans()))
        self.assertEqual(kid.wait(10), -signal.SIGKILL)

    def test_api_job_ceiling_runner_died_spares_everybody_else(self):
        kid = self.child()
        self.orphan(kid.pid, child_start="Mon Jan  1 00:00:00 2001")     # the pid is another process now
        self.orphan(kid.pid, child_start=None)
        self.orphan(kid.pid, billing="subscription")
        self.assertEqual(apiday.end_orphans(), [])
        self.assertIsNone(kid.poll())
        job = self.orphan(kid.pid)
        with mock.patch.object(proctree, "ps_table", return_value=None):
            self.assertEqual(apiday.end_orphans(), [])              # could not look: asked again
        self.assertNotIn("api_orphan", job.meta)

    @unittest.skipUnless(sys.platform.startswith("linux"), "the parent-death signal is Linux's")
    def test_api_job_ceiling_runner_died_the_kernel_ends_the_child(self):
        job = jobs.new_job("x", "claude", cwd=self.tmp.name, billing="api")
        code = ("import os, subprocess, sys, time\nfrom ccbridge import apiday, jobs\n"
                "cmd = apiday.bound(jobs.Job(sys.argv[1]), ['sleep', '60'], dict(os.environ))\n"
                "p = subprocess.Popen(cmd, start_new_session=True)\n"
                "print(p.pid, flush=True)\ntime.sleep(60)")
        runner = subprocess.Popen([sys.executable, "-c", code, str(job.dir)], stdout=subprocess.PIPE, text=True,
                                  cwd=str(config.repo_root()))
        self.addCleanup(runner.stdout.close)
        self.addCleanup(runner.wait)
        self.addCleanup(runner.kill)
        pid = int(runner.stdout.readline())
        self.addCleanup(proctree.signal_pid, pid, signal.SIGKILL)

        def name():
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                return f.read().split(b"\0")[0]
        self.assertTrue(proctree.wait_for(lambda: name() == b"sleep", time.time() + 10))    # the same pid, the program itself
        runner.kill()
        runner.wait()
        self.assertTrue(jobs._wait_gone(pid, 10))

    def test_api_job_ceiling_runner_died_binds_only_api_jobs(self):
        job = jobs.new_job("x", "claude", cwd=self.tmp.name, billing="subscription")
        self.assertEqual(apiday.bound(job, ["sleep"], os.environ), ["sleep"])
        job.update(billing="api")
        self.assertEqual(apiday.bound(job, ["/no/such/program"], os.environ), ["/no/such/program"])


class UsageLimitWait(ChoiceBase):
    def tick(self, wait_billing="subscription", key=True):
        until = time.time() + 3600
        wait = [{"id": "w", "billing": wait_billing, "usage": {"until": until, "reset": "", "when": "4pm"}}]
        started = []

        def start(t, cfg, window=True):
            started.append(t.id)
            t.update(status="active")
            return jobs.new_job("j", "beacon", cwd=str(self.home / t.id)), []
        with mock.patch.object(orch_board, "usage_waits", return_value=wait), mock.patch.object(orch_board, "start_task", start), \
                mock.patch.object(billing, "read_key", return_value="x" if key else None):
            text, _ = orch_board.tick_items(config.load(), window=False, only=lambda t: True)
        return started, text

    def api_usage_limit_wait_after_a_pause(self):
        """`pause_step._drain` follows tick's rule."""
        sub, api = self.pair()
        for t in (sub, api):
            t.update(status="queued")
        with mock.patch.object(orch_merge, "merge_tick", return_value=[]), \
                mock.patch.object(orch_tasks, "start_task", lambda *a, **k: orch_board.start_task(*a, **k)), \
                mock.patch.object(orch_board, "tick_items", lambda cfg, **k: (pause_step._drain(cfg), [])):
            started, lines = self.tick()
        self.assertEqual(started, [api.id], lines)
        self.assertTrue([ln for ln in lines if ln.startswith(f"still queued {sub.id}: ")], lines)

    def pair(self):
        return [self.task(billing=b, status="queued", queued_ts=time.time()) for b in ("subscription", "api")]

    def test_api_usage_limit_wait_only_the_api_task_starts(self):
        sub, api = self.pair()
        for t in (sub, api):
            t.update(status="queued")
        started, text = self.tick()
        self.assertEqual(started, [api.id], text)
        self.assertIn(f"still queued {sub.id}", text)

    def test_api_usage_limit_wait_holds_what_would_fall_back(self):
        for t in self.pair():
            t.update(status="queued")
        self.assertEqual(self.tick(key=False)[0], [])               # no key: it would run on the subscription
        self.config(api_day_usd_max=0)
        self.assertEqual(self.tick()[0], [])                        # no room today: the same

    def test_api_usage_limit_wait_of_an_api_job_holds_only_api_tasks(self):
        sub, api = self.pair()
        for t in (sub, api):
            t.update(status="queued")
        self.assertEqual(self.tick("api")[0], [sub.id])


# The independent review's checks name these four as functions of the module; each runs its case once, with setUp and cleanups.
def test_api_share_task_may_go_local():
    Share("api_share_task_may_go_local").debug()


def test_api_share_failed_creation_gives_its_place_back():
    ShareNewTask("api_share_failed_creation_gives_its_place_back").debug()


def test_api_job_ceiling_runner_died():
    RunnerDied("api_job_ceiling_runner_died").debug()


def test_api_usage_limit_wait_after_a_pause():
    UsageLimitWait("api_usage_limit_wait_after_a_pause").debug()

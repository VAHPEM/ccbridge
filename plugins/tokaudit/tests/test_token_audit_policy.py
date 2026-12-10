# -*- coding: utf-8 -*-
"""Token audit policy (test_token_audit_policy_*): one test per rule; time and the board's alerts are injected
(`tick_step(now=, alerts=)`), never slept; the worker start is replaced by a job dir that never runs."""
import io
import json
from contextlib import redirect_stdout
import os
import sys
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_token_audit import AuditBase  # noqa: E402
import tokaudit_fixtures as fx  # noqa: E402

from ccbridge import config, jobs, orchestrator, tasks, webusage  # noqa: E402
from ccbridge_tokaudit import tokaudit_state as state, tokaudit_tick, tokaudit_worker  # noqa: E402

MIN = 60


class PolicyBase(AuditBase):
    def setUp(self):
        super().setUp()
        self.repo = os.path.realpath(str(self.project))
        self.key = state.repo_key(self.repo)
        self.started = []
        p = mock.patch.object(tokaudit_worker, "start", side_effect=self.fake_start)
        p.start()
        self.addCleanup(p.stop)

    def fake_start(self, cfg, st, now):
        j = jobs.new_job("token audit", "claude", cwd=str(self.tmp), token_audit=st["key"])
        j.update(status="running")
        self.started.append(j)
        return j

    def step(self, t, alert=("burn",), cfg=None):
        return tokaudit_tick.tick_step(cfg or config.load(), now=t, alerts=lambda c: {self.repo: list(alert)})

    def st(self):
        return state.load(self.key, self.repo)

    def put(self, **fields):
        st = self.st()
        st.update(fields)
        state.save(st)
        return st

    def sustain(self, t0):
        """Checks at t0, +16 min, +32 min (all alerting): the trigger holds from t0 + 32 min."""
        for dt in (0, 16 * MIN, 32 * MIN):
            self.assertEqual(self.step(t0 + dt), [])
        return t0 + 33 * MIN


class TestPolicy(PolicyBase):
    def test_token_audit_policy_one_spike_never_triggers(self):
        self.heavy()
        t0 = self.now
        self.step(t0)                                  # alert
        self.step(t0 + 16 * MIN, alert=())             # gone: the streak ends
        self.step(t0 + 32 * MIN)                       # back: a new streak starts here
        for dt in (33, 40, 46):
            self.assertEqual(self.step(t0 + dt * MIN), [])
        self.assertIsNone(self.st()["last_analysis"])

    def test_token_audit_policy_sustained_trigger_runs_analysis_then_worker(self):
        self.heavy()
        t = self.sustain(self.now)
        (line,) = self.step(t)
        self.assertIn("analysis written", line)
        st = self.st()
        self.assertTrue(Path(st["last_analysis"]["md"]).is_file())
        self.assertTrue(st["pending_worker"]["new"])
        (line,) = self.step(t + 1)                     # the next call: step 2, one step per call
        self.assertIn(f"worker job {self.started[0].id} started", line)
        self.assertEqual(self.st()["audits"][0]["status"], "running")

    def test_token_audit_policy_analysis_at_most_once_per_hour(self):
        _, run = self.task_run()
        fx.write_session(str(run), self.now - 3600, cwd=self.repo, ctx=(20_000,), reads=0, big_result=10, mcp_tools=0,
                         model="claude-sonnet-5-5")       # quiet: no signal, so no worker either
        t = self.sustain(self.now)
        self.assertEqual(len(self.step(t)), 1)
        first = self.st()["last_analysis"]["ts"]
        for dt in (1, 20, 59):
            self.step(t + dt * MIN)
        self.assertEqual(self.st()["last_analysis"]["ts"], first)
        self.step(t + 61 * MIN)
        self.assertEqual(self.st()["last_analysis"]["ts"], t + 61 * MIN)
        self.assertIn("no signal fired", self.st()["note"])
        self.assertEqual(self.started, [])

    def test_token_audit_policy_same_signals_start_no_worker(self):
        self.heavy()
        sigs = ["peak_ctx", "idle_gaps", "big_result", "rereads", "bash_heavy", "mcp_heavy", "opus_mechanical",
                "big_whole_read"]
        old = self.now - 3 * 86400
        self.put(audits=[{"stamp": "x", "started": old, "signals": sigs, "status": "closed"}])
        t = self.sustain(self.now)
        self.step(t)
        st = self.st()
        self.assertIsNone(st["pending_worker"])
        self.assertIn("same causes as the audit of " + time.strftime("%Y-%m-%d", time.gmtime(old)), st["note"])
        self.step(t + 1)
        self.assertEqual(self.started, [])
        self.assertTrue(any("same causes" in ln for ln in tokaudit_tick.status_lines(config.load(), self.repo)))

    def test_token_audit_policy_per_repo_cooldown(self):
        self.heavy()
        self.put(audits=[{"stamp": "x", "started": self.now - 2 * 3600, "signals": ["peak_ctx"], "status": "closed"}])
        t = self.sustain(self.now)
        self.step(t)                                   # new signals: pending
        self.assertEqual(self.step(t + 1), [])
        self.assertTrue(self.st()["waiting"].startswith("cooldown: 21h"), self.st()["waiting"])
        self.assertEqual(self.started, [])

    def test_token_audit_policy_global_caps(self):
        self.heavy()
        other = state.new_state("other-1", "/elsewhere/other")
        other["audits"] = [{"stamp": "y", "started": self.now - 60, "signals": [], "status": "running", "job": "nojob"}]
        with mock.patch.object(tokaudit_worker, "poll", return_value=None):
            state.save(other)
            t = self.sustain(self.now)
            self.step(t)
            self.step(t + 1)
        self.assertEqual(self.st()["waiting"], "another audit worker runs")
        other["audits"] = [{"stamp": f"y{i}", "started": self.now - 3600 * (i + 1), "signals": [], "status": "closed"}
                           for i in range(3)]
        state.save(other)
        self.step(t + 2)
        self.assertEqual(self.st()["waiting"], "3 audit workers in the last 24 h")
        self.assertEqual(self.started, [])

    def test_token_audit_policy_usage_limit_near_skips(self):
        self.heavy()
        j = jobs.new_job("x", "beacon", cwd=str(self.tmp))
        j.update(status="needs_orchestrator", ended_ts=self.now - 3600)
        jobs.write_json(j.p("result.json"), {"status": "needs_orchestrator", "why": "gate:usage_limit"})
        t = self.sustain(self.now)
        self.step(t)
        self.step(t + 1)
        self.assertIn("usage limit near: job " + j.id, self.st()["waiting"])
        j.update(ended_ts=self.now - 6 * 3600)         # more than 5 h ago: no longer near
        self.step(t + 2)
        self.assertEqual(len(self.started), 1)

    def jobs_with(self, ctx, created, n=5):
        out = []
        for i in range(n):
            j = jobs.new_job("w", "claude", cwd=self.repo)
            with open(j.p("stream.jsonl"), "w") as f:
                for e in fx.session_lines(created + i, cwd=self.repo, ctx=(ctx, ctx), reads=0, mcp_tools=0):
                    f.write(json.dumps(e) + "\n")
            j.update(status="done", created_ts=created + i, ended_ts=created + i + 5)
            out.append(j)
        return out

    def done_task(self):
        t = tasks.new_task("Token audit: apply safe changes", repo=self.repo, mode="beacon")
        t.update(status="done", finished=jobs.now_iso())
        return t

    def test_token_audit_policy_measurement_window(self):
        self.jobs_with(100_000, self.now - 5 * 86400)
        t = self.done_task()
        a0 = self.now - 4 * 86400
        self.put(audits=[{"stamp": "x", "started": a0, "signals": ["peak_ctx"], "status": "written", "task": t.id}])
        self.step(self.now)                            # bookkeeping: the task is done
        a = self.st()["audits"][0]
        self.assertIsNotNone(a["task_done"])
        self.assertIn("measuring: 0/5 jobs", tokaudit_tick.policy.blocked(self.st(), self.now, config.load()))
        self.jobs_with(50_000, a["task_done"] + 10, n=4)
        self.step(self.now + 1)
        self.assertIn("measuring: 4/5", tokaudit_tick.policy.blocked(self.st(), self.now, config.load()))
        self.jobs_with(50_000, a["task_done"] + 100, n=1)
        (line,) = self.step(self.now + 2)
        a = self.st()["audits"][0]
        self.assertIn("tokens per turn -50%", line)
        self.assertAlmostEqual(a["gain"], 0.5, places=3)
        self.assertFalse(a["fruitless"])
        self.assertEqual(len(a["before"]["jobs"]), 5)
        self.assertEqual(tokaudit_tick.policy.blocked(self.st(), self.now, config.load()), "")

    def test_token_audit_policy_auto_off_after_fruitless_and_reset(self):
        self.jobs_with(100_000, self.now - 5 * 86400)
        t1, t2 = self.done_task(), self.done_task()
        self.put(audits=[{"stamp": "a", "started": self.now - 4 * 86400, "signals": [], "status": "written",
                          "task": t1.id, "task_done": self.now - 4 * 86400 + 10, "measured": 1, "fruitless": True},
                         {"stamp": "b", "started": self.now - 3 * 86400, "signals": [], "status": "written",
                          "task": t2.id}])
        self.step(self.now)
        a = self.st()["audits"][1]
        self.jobs_with(98_000, a["task_done"] + 10)    # 2% better: fruitless
        (line,) = self.step(self.now + 1)
        st = self.st()
        self.assertTrue(st["audits"][1]["fruitless"])
        self.assertIn("2 audits changed tokens per turn by less than 10%", st["auto_off"]["reason"])
        self.assertIn("automatic audits OFF", line)
        (item,) = tokaudit_tick.items(config.load())
        self.assertIn("automatic audits off", item["attention"])
        _, board = orchestrator.board_items(config.load(), factory=True)
        self.assertIn(item["id"], [i["id"] for i in board])
        self.assertTrue(tokaudit_tick.policy.blocked(st, self.now, config.load()).startswith("auto_off"))
        self.cc("audit", "reset", self.repo)
        st = self.st()
        self.assertIsNone(st["auto_off"])
        self.assertEqual(tokaudit_tick.items(config.load()), [])
        self.assertTrue(all(a.get("fruitless_reset") for a in st["audits"] if a.get("fruitless")))

    def test_token_audit_policy_audit_tokens_excluded_from_burn(self):
        """A follow-up task's run burning 20M tokens in the last hour: shown in the repo's tokens, never its alert."""
        t = tasks.new_task("Token audit: apply safe changes", repo=self.repo, mode="beacon")
        run = self.runs / t.id
        fx.write_session(str(run), self.now - 1800, cwd=self.repo, ctx=(10_000_000, 10_000_000), reads=0, mcp_tools=0)
        runs = [{"id": t.id, "project": "project", "repo": self.repo, "status": "done"}]

        def alerts():
            repos = [{"project": "project", "repo": self.repo}]
            webusage._cache.clear()
            webusage.annotate(str(self.runs), [dict(r) for r in runs], repos, self.now)
            return repos[0]

        self.assertEqual([a["kind"] for a in alerts()["alerts"]], ["burn"])    # counted without the tag
        self.put(audits=[{"stamp": "x", "started": self.now - 7200, "signals": [], "status": "written", "task": t.id}])
        r = alerts()
        self.assertEqual(r["alerts"], [])
        self.assertGreater(r["tokens_7d"]["total"], 19_000_000)                # still shown
        self.assertIsNotNone(r["audit"])

    def test_token_audit_policy_off_switch(self):
        self.heavy()
        (self.home / "config.json").write_text(json.dumps({"token_audit": False}))
        cfg = config.load()
        for dt in range(0, 120, 5):
            self.assertEqual(self.step(self.now + dt * MIN, cfg=cfg), [])
        self.assertFalse((self.home / "audits").exists())
        self.assertEqual(tokaudit_tick.items(cfg), [])

    def test_token_audit_policy_sustain_two_checks_measured_between_checks(self):
        """One alerting check never counts, however long ago: the window is measured between two checks."""
        cfg = config.load()
        t0 = self.now
        one = {"alert_kinds": ["burn"], "alert_since": t0, "last_check": t0}
        self.assertFalse(tokaudit_tick.policy.sustained(one, t0 + 3 * 3600, cfg))
        two = dict(one, last_check=t0 + 30 * MIN)
        self.assertTrue(tokaudit_tick.policy.sustained(two, t0 + 31 * MIN, cfg))
        self.assertFalse(tokaudit_tick.policy.sustained(dict(one, last_check=t0 + 29 * MIN), t0 + 3 * 3600, cfg))

    def test_token_audit_policy_sustain_two_checks_config_refused(self):
        """check interval >= sustain window: refused (no check, no analysis, no worker) and one attention line."""
        self.heavy()
        for every, sustain in ((60, 30), (30, 30), (0, 30)):
            (self.home / "config.json").write_text(json.dumps({"token_audit_check_every_min": every,
                                                               "token_audit_sustain_min": sustain}))
            cfg = config.load()
            for dt in (0, 31, 62, 93, 124):
                self.assertEqual(self.step(self.now + dt * MIN, cfg=cfg), [])
            self.assertFalse((self.home / "audits").exists())
            (item,) = tokaudit_tick.items(cfg)
            self.assertEqual(item["id"], "audit-config")
            self.assertIn("must be above 0 and below token_audit_sustain_min", item["attention"])
            self.assertIn("config refused", "\n".join(tokaudit_tick.status_lines(cfg)))
        (self.home / "config.json").write_text(json.dumps({"token_audit_check_every_min": 15}))
        self.assertEqual(tokaudit_tick.items(config.load()), [])

    def test_token_audit_followup_lost_or_failed_to_start_is_final(self):
        """A follow-up task that ends failed_to_start / lost is final: one tick line, an attention line until
        `audit ack`, and the repo is no longer blocked by a "follow-up task open" forever."""
        from ccbridge import cli
        cfg = config.load()
        for ending in ("failed_to_start", "lost"):
            t = tasks.new_task("Token audit: apply safe changes", repo=self.repo, mode="beacon")
            t.update(status=ending)
            self.put(audits=[{"stamp": "x", "started": self.now - 86400, "signals": ["peak_ctx"], "status": "written",
                              "task": t.id}])
            self.assertIn(f"follow-up task {t.id} open", tokaudit_tick.policy.blocked(self.st(), self.now, cfg))
            (line,) = self.step(self.now)
            self.assertIn(f"follow-up task {t.id} ended {ending}", line)
            a = self.st()["audits"][0]
            self.assertEqual((a["task_failed"], a["outcome"]), (ending, ending))
            self.assertEqual(tokaudit_tick.policy.blocked(self.st(), self.now, cfg), "")
            self.assertNotIn(t.id, "".join(self.step(self.now + 1)))            # reported once
            (item,) = tokaudit_tick.items(cfg)
            self.assertEqual(item["id"], f"audit-task:{self.key}:{t.id}")
            self.assertIn(ending, item["attention"])
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["audit", "ack", self.repo]), 0)
            self.assertEqual(tokaudit_tick.items(cfg), [])

    def test_token_audit_policy_clock_going_back_restarts_the_streak(self):
        self.heavy()
        self.put(alert_since=self.now + 3600, alert_kinds=["burn"], last_check=self.now + 3600)
        self.step(self.now)                            # last_check ahead: a check now; the streak starts again
        self.assertEqual(self.st()["alert_since"], self.now)
        self.assertEqual(self.step(self.now + 5 * MIN), [])
        self.assertIsNone(self.st()["last_analysis"])

    def test_token_audit_policy_busy_lock_skips_the_round(self):
        self.heavy()
        with state.held():
            with mock.patch.object(tokaudit_tick.policy, "check") as chk:
                self.assertEqual(self.step(self.now), [])
        chk.assert_not_called()

    def test_token_audit_policy_cheap_path_is_cheap(self):
        """Between checks, with nothing due: stat + small JSON reads only (measured)."""
        self.heavy()
        self.step(self.now)
        with mock.patch.object(tokaudit_tick.policy, "default_alerts") as full:
            t = time.perf_counter()
            for i in range(50):
                self.assertEqual(tokaudit_tick.tick_step(config.load(), now=self.now + 60 + i), [])
            per = (time.perf_counter() - t) / 50
        full.assert_not_called()
        self.assertLess(per, 0.05, per)
        print(f"\ntoken audit cheap path: {per * 1000:.2f} ms per tick")

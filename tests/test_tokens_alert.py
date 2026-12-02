# -*- coding: utf-8 -*-
"""The Factory's token alert (test_token_alert_*): a task's last job over `usage_job_usd_max` / `usage_job_ctx_max`
or the task's jobs together over `usage_task_usd_max` give ONE attention line in `tick` and `watch` (a signal per
job / per task, so each is new once), with the action: stop at a checkpoint and `task continue`, or split the task."""
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import Base  # noqa: E402

from ccbridge import cli_watch, config, jobs, jobtokens, orch_board, orchestrator, tasks  # noqa: E402


def usage(usd=None, ctx=0, read=1000):
    return {"input": 0, "output": 0, "cache_read": read, "cache_write": 0, "usd": usd, "sessions": 1, "ctx": ctx}


class TestTokenAlert(Base):
    def task(self, *usages):
        ids = []
        for u in usages:
            j = jobs.new_job("x", "beacon", cwd=str(self.project))
            j.update(status="done", ended_ts=time.time())
            jobs.write_json(j.p("result.json"), {"status": "done", "usage": u})
            ids.append(j)
        t = tasks.new_task("tok alert", repo=str(self.project))
        t.update(jobs=[j.id for j in ids])
        return t, ids

    def items(self):
        _, items = orchestrator.board_items(config.load())
        return items

    def test_token_alert_job_cost_one_line_in_watch(self):
        t, (j,) = self.task(usage(usd=25.0))
        out = []
        with mock.patch.object(orchestrator, "eureka_caller", return_value=("factory", None)):
            cli_watch.watch(config.load(), interval=0, rounds=3, out=out.append, sleep=lambda s: None, window=False)
        tok = [line for line in out if "token alert" in line]
        self.assertEqual(len(tok), 1, out)                       # once, not every round
        self.assertTrue(tok[0].startswith(f"{t.id}: token alert: job {j.id} used $25.00 (over $20.00): "), tok)
        self.assertIn(f"`ccbridge task continue {t.id}`", tok[0])
        self.assertIn("split the task", tok[0])
        state = [line for line in out if "done: all problems settled" in line]
        self.assertEqual(len(state), 1, out)                     # the state line keeps its own text
        self.assertNotIn("token alert", state[0])

    def test_token_alert_tick_lists_it_and_its_signal_is_stable(self):
        t, (j,) = self.task(usage(usd=1.0, ctx=420_000))
        first, again = self.items(), self.items()
        sig = f"tokens:job:{j.id}"
        mine = [i for i in first if i["id"] == t.id]
        self.assertEqual(len(mine), 1)
        self.assertIn(sig, mine[0]["signals"])
        self.assertIn("context 420k (over 300k)", mine[0]["attention"])
        self.assertEqual([i["signals"] for i in first], [i["signals"] for i in again])  # tick's baseline holds it
        out = self.cc("tick").stdout
        self.assertEqual(out.count("token alert"), 1, out)
        self.assertIn(f"{t.id}: ", out)

    def test_token_alert_running_job_says_stop_at_checkpoint(self):
        t, (j,) = self.task(usage(usd=30.0, ctx=500_000))
        got = jobtokens.alerts(config.load(), t.id, j, "running", None)
        self.assertEqual([s for s, _ in got], [f"tokens:job:{j.id}"])  # one signal for both limits
        text = got[0][1]
        self.assertIn("$30.00 (over $20.00) and context 500k (over 300k)", text)
        self.assertIn(f"stop it at a checkpoint (`ccbridge stop {j.id}`), then `ccbridge task continue {t.id}`", text)
        self.assertNotIn(";", text)                              # attention parts are joined by ";"

    def test_token_alert_task_total_once_per_task(self):
        t, jl = self.task(usage(usd=18.0), usage(usd=18.0), usage(usd=18.0))
        got = dict(jobtokens.alerts(config.load(), t.id, jl[-1], "done", jobtokens.of_task(t)))
        self.assertEqual(set(got), {"tokens:task"})               # no job over its own limit
        self.assertIn("task total $54.00 (over $50.00", got["tokens:task"])
        self.assertIn("split the remaining work", got["tokens:task"])
        out = []
        with mock.patch.object(orchestrator, "eureka_caller", return_value=("factory", None)):
            cli_watch.watch(config.load(), interval=0, rounds=2, out=out.append, sleep=lambda s: None, window=False)
        tok = [line for line in out if "token alert" in line]
        self.assertEqual(len(tok), 1, out)
        self.assertIn(f"{t.id}: token alert: task total $54.00", tok[0])

    def test_token_alert_under_thresholds_or_raised_limits_say_nothing(self):
        t, (j,) = self.task(usage(usd=19.0, ctx=290_000))
        self.assertEqual(jobtokens.alerts(config.load(), t.id, j, "done", jobtokens.of_task(t)), [])
        t2, (j2,) = self.task(usage(usd=60.0, ctx=400_000))
        cfg = dict(config.load(), usage_job_usd_max=100, usage_job_ctx_max=1_000_000, usage_task_usd_max=100)
        self.assertEqual(jobtokens.alerts(cfg, t2.id, j2, "done", jobtokens.of_task(t2)), [])
        old = jobs.new_job("old", "beacon", cwd=str(self.project))       # an old job: no usage, no alert
        jobs.write_json(old.p("result.json"), {"status": "done", "cost_usd": 99.0})
        self.assertEqual(jobtokens.alerts(config.load(), t.id, old, "done", None), [])
        self.assertFalse(any(s.startswith("tokens:") for i in self.items() if i["id"] == t.id for s in i["signals"]))

    def test_token_alert_thresholds_in_config(self):
        cfg = config.load()
        self.assertEqual((cfg["usage_job_usd_max"], cfg["usage_job_ctx_max"], cfg["usage_task_usd_max"]),
                         (20.0, 300_000.0, 50.0))
        self.assertGreater(cfg["usage_job_ctx_max"], config.DEFAULTS["beacon_defaults"]["max_session_context_tokens"])
        cfgfile = self.home / "config.json"
        cfgfile.parent.mkdir(parents=True, exist_ok=True)
        cfgfile.write_text(json.dumps({"usage_job_usd_max": "lots"}))
        with self.assertRaises(SystemExit):
            config.load()
        cfgfile.write_text(json.dumps({"usage_job_usd_max": 5}))
        self.assertEqual(config.load()["usage_job_usd_max"], 5.0)


if __name__ == "__main__":
    unittest.main()

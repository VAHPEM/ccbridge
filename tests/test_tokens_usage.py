# -*- coding: utf-8 -*-
"""Token usage recorded (test_task_token_usage_*): the runner stores each job's usage (input, output, cache read,
cache write, total, cost equivalent) in result.json, read by the board's own stream-json reader (`webusage`); a beacon
job counts only the run's sessions it added; tasks and plans sum their jobs / linked tasks; the board line shows
`tok 1.2M`, the digest and `task show` the full line; old jobs without usage show nothing and never crash."""
import json
import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import Base  # noqa: E402

from ccbridge import config, jobs, jobtokens, orch_board, tasks  # noqa: E402

# a claude -p stand-in whose session reports usage like Claude Code's stream-json (assistant messages + result)
FAKE = r'''#!/usr/bin/env python3
import json, sys
def emit(o):
    sys.stdout.write(json.dumps(o) + "\n"); sys.stdout.flush()
emit({"type": "system", "subtype": "init", "session_id": "s1", "model": "m", "permissionMode": "auto", "cwd": "."})
emit({"type": "assistant", "session_id": "s1", "message": {"id": "m1", "usage": {"input_tokens": 100,
      "cache_creation_input_tokens": 20000, "cache_read_input_tokens": 0, "output_tokens": 5},
      "content": [{"type": "text", "text": "working"}]}})
emit({"type": "assistant", "session_id": "s1", "message": {"id": "m2", "usage": {"input_tokens": 50,
      "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 20000, "output_tokens": 7},
      "content": [{"type": "text", "text": "done"}]}})
emit({"type": "result", "subtype": "success", "is_error": False, "session_id": "s1", "result": "done",
      "num_turns": 2, "duration_ms": 10, "total_cost_usd": 1.25,
      "usage": {"input_tokens": 150, "cache_creation_input_tokens": 21000, "cache_read_input_tokens": 1200000,
                "output_tokens": 900}})
'''


def session_lines(mid, read, usd):
    return (json.dumps({"type": "assistant", "message": {"id": mid, "usage": {
        "input_tokens": 10, "cache_read_input_tokens": read, "output_tokens": 2}}}) + "\n"
        + json.dumps({"type": "result", "total_cost_usd": usd, "usage": {
            "input_tokens": 10, "cache_read_input_tokens": read, "output_tokens": 2}}) + "\n")


def usage(total_read, usd=None):
    u = {"input": 0, "output": 0, "cache_read": total_read, "cache_write": 0, "sessions": 1, "ctx": 0}
    if usd is not None:
        u["usd"] = usd
    return u


class TestTaskTokenUsage(Base):
    def ended_job(self, result, kind="claude"):
        j = jobs.new_job("x", kind, cwd=str(self.project))
        j.update(status="done", ended_ts=time.time())
        jobs.write_json(j.p("result.json"), result)
        return j

    def task_with(self, *job_list, **data):
        t = tasks.new_task("tok task", **data)
        t.update(jobs=[j.id for j in job_list])
        return t

    def test_task_token_usage_runner_stores_job_usage(self):
        fake = self.tmp / "claude-usage"
        fake.write_text(FAKE)
        fake.chmod(0o755)
        self.cc_done("run", "--cwd", str(self.project), "--prompt", "go", extra_env={"CCBRIDGE_CLAUDE": str(fake)})
        j = jobs.resolve()
        u = j.result["usage"]
        self.assertEqual((u["input"], u["cache_write"], u["cache_read"], u["output"]), (150, 21000, 1200000, 900))
        self.assertEqual(u["total"], 150 + 21000 + 1200000 + 900)
        self.assertAlmostEqual(u["usd"], 1.25)
        self.assertEqual(u["sessions"], 1)
        self.assertEqual(u["ctx"], 50 + 1000 + 20000)           # the last turn's context
        out = self.cc("digest", j.id).stdout
        self.assertIn("tokens 1.2M (in 150 · out 900 · cache read 1.2M · cache write 21k) · $1.25 · 1 session", out)

    def test_task_token_usage_beacon_job_counts_only_its_sessions(self):
        run = self.tmp / "run"
        (run / "sessions").mkdir(parents=True)
        (run / "sessions" / "20261202-100000-1-001.jsonl").write_text(session_lines("a", 1000, 1.0))
        j = jobs.new_job("b", "beacon", cwd=str(self.project), beacon_run=str(run))
        j.update(**{jobtokens.BEFORE_KEY: jobtokens.session_names(str(run))})
        self.assertIsNone(jobtokens.measure(j))                 # nothing of its own yet
        (run / "sessions" / "20261202-110000-2-001.jsonl").write_text(session_lines("b", 5000, 2.0))
        (run / "sessions" / "20261202-120000-3-001.jsonl").write_text(session_lines("c", 7000, 0.5))
        u = jobtokens.measure(j)
        self.assertEqual((u["cache_read"], u["input"], u["output"], u["sessions"]), (12000, 20, 4, 2))
        self.assertAlmostEqual(u["usd"], 2.5)
        self.assertEqual(jobtokens.of_job(j, "running"), u)     # a live job: measured now
        old = jobs.new_job("old", "beacon", cwd=str(self.project), beacon_run=str(run))
        self.assertIsNone(jobtokens.measure(old))               # an older runner's job: its sessions are unknown

    def test_task_token_usage_summed_per_task_and_plan_and_board_line(self):
        a = self.ended_job({"status": "done", "usage": usage(1_000_000, 2.0)})
        b = self.ended_job({"status": "done", "usage": usage(200_000)})
        old = self.ended_job({"status": "done", "cost_usd": 0.3})       # an older job: no usage
        t1 = self.task_with(a, b, old, repo=str(self.project))
        u = jobtokens.of_task(t1)
        self.assertEqual((u["cache_read"], u["total"], u["sessions"]), (1_200_000, 1_200_000, 2))
        self.assertAlmostEqual(u["usd"], 2.0)
        c = self.ended_job({"status": "done", "usage": usage(300_000, 1.0)})
        t2 = self.task_with(c, repo=str(self.project))
        plan = self.task_with(mode="plan", repo=str(self.project),
                              links={"P1": t1.id, "P2": t2.id, "P3": t2.id, "P4": "gone-task", "P5": "../x"})
        p = jobtokens.of_plan(plan)
        self.assertEqual(p["total"], 1_500_000)                 # each linked task once; missing / odd links: nothing
        self.assertAlmostEqual(p["usd"], 3.0)
        cfg = config.load()
        line = orch_board._line(orch_board.task_view(cfg, t1))
        self.assertIn("· tok 1.2M $2.00", line)
        self.assertIn("· tok 1.5M $3.00", orch_board._line(orch_board.task_view(cfg, plan)))
        show = self.cc("task", "show", t1.id).stdout
        self.assertIn("tokens 1.2M (in 0 · out 0 · cache read 1.2M · cache write 0) · $2.00 · 2 sessions", show)
        self.assertIn("tok 1.0M", show)                         # each job's line
        self.assertIn("tokens 1.5M (in 0 · out 0 · cache read 1.5M · cache write 0) · $3.00 · 3 sessions (linked tasks)",
                      self.cc("task", "show", plan.id).stdout)  # the plan's summary

    def test_task_token_usage_old_jobs_show_nothing(self):
        old = self.ended_job({"status": "done", "cost_usd": 0.3})
        bare = self.ended_job({"status": "done", "usage": "garbage"})
        t = self.task_with(old, bare, repo=str(self.project))
        self.assertIsNone(jobtokens.of_task(t))
        self.assertEqual(jobtokens.short(None), "")
        self.assertEqual(jobtokens.line(None), "")
        self.assertNotIn("tok ", orch_board._line(orch_board.task_view(config.load(), t)))
        self.assertNotIn("tokens", self.cc("digest", old.id).stdout)
        self.assertNotIn("tokens ", self.cc("task", "show", t.id).stdout)
        os.unlink(old.p("result.json"))                          # no result at all: nothing either
        self.assertIsNone(jobtokens.of_job(old))

    def test_task_token_usage_malformed_stored_values(self):
        u = jobtokens.clean({"input": "x", "output": -5, "cache_read": float("nan"), "cache_write": True,
                             "usd": float("inf"), "sessions": 2.0})
        self.assertEqual((u["input"], u["output"], u["cache_read"], u["cache_write"], u["usd"], u["sessions"]),
                         (0, 0, 0, 0, None, 2))
        self.assertIsNone(jobtokens.clean(["no"]))
        self.assertEqual(jobtokens.add(None, None), None)


if __name__ == "__main__":
    unittest.main()

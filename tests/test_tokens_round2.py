# -*- coding: utf-8 -*-
"""Token usage, review round 2: a resumed session counted once (test_token_resumed_session_once), a lost job's
measured tokens kept (test_token_lost_job_counted), the watch alert's action within the line (test_token_alert_line_fits)."""
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import Base  # noqa: E402

from ccbridge import cli_watch, jobs, jobtokens, tasks  # noqa: E402

U = {"input_tokens": 10, "output_tokens": 100, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 50}


def session_file(path, sid, mid, usd):
    with open(path, "w") as f:
        f.write(json.dumps({"type": "system", "subtype": "init", "session_id": sid}) + "\n")
        f.write(json.dumps({"type": "assistant", "message": {"id": mid, "usage": U}}) + "\n")
        f.write(json.dumps({"type": "result", "session_id": sid, "usage": U, "total_cost_usd": usd}) + "\n")


class TestTokenRound2(Base):
    def beacon_job(self, files):
        run = self.project / "run"
        (run / "sessions").mkdir(parents=True, exist_ok=True)
        for name, sid, mid, usd in files:
            session_file(str(run / "sessions" / name), sid, mid, usd)
        j = jobs.new_job("b", "beacon", cwd=str(self.project))
        j.update(beacon_run=str(run), token_sessions_before=[])
        return j

    def test_token_resumed_session_once(self):
        # one session resumed by beacon's watchdog: $5 so far, then a running total of $8 -> $8, one session
        j = self.beacon_job([("20261202-100001-1-001.jsonl", "S1", "m1", 5.0),
                             ("20261202-110001-1-002.jsonl", "S1", "m2", 8.0),
                             ("20261202-120001-1-003.jsonl", "S2", "m3", 1.5)])
        u = jobtokens.measure(j)
        self.assertAlmostEqual(u["usd"], 9.5)
        self.assertEqual(u["sessions"], 2)
        self.assertEqual(u["input"], 30)        # each invocation's own counters add
        # two jobs of one session (`ccbridge resume`): the task / plan sum keeps the larger running total
        a = {"input": 1, "output": 1, "cache_read": 1, "cache_write": 1, "sessions": 1, "ctx": 5, "usd": 5.0,
             "usd_by_session": {"sid:S9": 5.0}}
        b = dict(a, usd=8.0, ctx=7, usd_by_session={"sid:S9": 8.0})
        old = {"input": 1, "output": 0, "cache_read": 0, "cache_write": 0, "sessions": 1, "ctx": 0, "usd": 0.5}
        ja, jb, jo = (jobs.new_job("x", "claude", cwd=str(self.project)) for _ in range(3))
        for job, usage in ((ja, a), (jb, b), (jo, old)):
            job.update(status="done", ended_ts=time.time())
            jobs.write_json(job.p("result.json"), {"usage": usage})
        t = tasks.new_task("tok task")
        t.update(jobs=[ja.id, jb.id, jo.id])
        total = jobtokens.of_task(tasks.Task(t.dir))
        self.assertAlmostEqual(total["usd"], 8.5)        # not 13.5: S9 once, the stored usage without ids kept
        self.assertEqual(total["sessions"], 2)
        self.assertEqual(total["total"], 9)
        # the task alert follows the same sum: $8.5 is under a $10 limit (the double count, $13.5, was over)
        self.assertEqual([s for s, _ in jobtokens.alerts({"usage_task_usd_max": 10}, t.id, None, None, total)], [])

    def test_token_lost_job_counted(self):
        dead = subprocess.Popen(["/usr/bin/true"])
        dead.wait()
        lost = jobs.new_job("lost", "claude", cwd=str(self.project))
        lost.update(status="running", runner_pid=dead.pid, created_ts=0, started_ts=1)
        with open(lost.p("stream.jsonl"), "w") as f:
            for i in range(3):
                f.write(json.dumps({"type": "assistant", "message": {"id": f"m{i}", "usage": U}}) + "\n")
        self.assertEqual(lost.status(), "lost")
        u = jobtokens.of_job(lost)
        self.assertIsNotNone(u)
        self.assertEqual(u["cache_read"], 3000)
        # an old ended job (a result.json written before usage was stored) still shows nothing
        old = jobs.new_job("old", "claude", cwd=str(self.project))
        old.update(status="done", ended_ts=time.time())
        jobs.write_json(old.p("result.json"), {"cost_usd": 1.0})
        with open(old.p("stream.jsonl"), "w") as f:
            f.write(json.dumps({"type": "assistant", "message": {"id": "o", "usage": U}}) + "\n")
        self.assertIsNone(jobtokens.of_job(old))
        t = tasks.new_task("tok task")
        t.update(jobs=[lost.id, old.id])
        self.assertEqual(jobtokens.of_task(tasks.Task(t.dir))["cache_read"], 3000)

    def test_token_alert_line_fits(self):
        tid = "t1202-170001-ccbridge-one-token-rule-for"
        jid = "20261202-170002-ccbridge-one-token-rule-for-ever"

        class J:
            id = jid
        big = {"input": 1, "output": 1, "cache_read": 1, "cache_write": 1, "total": 4, "usd": 1234.56, "sessions": 1,
               "ctx": 9876543}
        orig = jobtokens.of_job
        jobtokens.of_job = lambda job, st=None: big
        try:
            for st in ("running", "needs_orchestrator"):
                sig, text = jobtokens.alerts({}, tid, J(), st, None)[0]
                line = cli_watch.event_line({"id": tid, "attention": text}, sig)
                self.assertLessEqual(len(line), cli_watch.LINE_MAX)
                self.assertIn(f"`ccbridge task continue {tid}`", line)
                self.assertIn("split the task", line)
                if st == "running":
                    self.assertIn(f"`ccbridge stop {jid}`", line)
                    self.assertIn("checkpoint", line)
            sig, text = jobtokens.alerts({}, tid, None, None, big)[0]
            line = cli_watch.event_line({"id": tid, "attention": text}, sig)
            self.assertLessEqual(len(line), cli_watch.LINE_MAX)
            self.assertIn(f"`ccbridge task continue {tid}`", line)
            self.assertIn("$1234.56", line)
        finally:
            jobtokens.of_job = orig


if __name__ == "__main__":
    unittest.main()

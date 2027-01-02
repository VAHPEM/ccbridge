# -*- coding: utf-8 -*-
"""REQ-51: a review task's jobs start Claude Code with CLAUDE_CODE_PROMPT_CACHE_TTL=5m; every other job keeps its
environment; config `review_prompt_cache_ttl` ("" = off); a value already in the environment is kept."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ccbridge import config, runner

VAR = runner.TTL_VAR


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": self.tmp.name})
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop(VAR, None)

    def task(self, tid, **d):
        t = Path(self.tmp.name) / "tasks" / tid
        t.mkdir(parents=True)
        (t / "task.json").write_text(json.dumps(d))
        return tid

    def spawn(self, tid, cfg=None, env_ttl=None):
        """-> the environment keys a job of task `tid` is spawned with (Popen faked)."""
        job = mock.Mock(meta={"task": tid} if tid else {})
        seen = {}
        with mock.patch.object(runner.subprocess, "Popen", lambda cmd, **kw: seen.update(kw) or mock.Mock(pid=1)), \
                mock.patch.object(runner.jobkill, "Watch"), mock.patch.object(runner, "stop_requested", return_value=False), \
                mock.patch.object(runner.jobs, "proc_start", return_value=None), \
                mock.patch.object(runner.config, "load", return_value=dict(config.DEFAULTS, **(cfg or {}))), \
                mock.patch.dict(os.environ, {VAR: env_ttl} if env_ttl else {}):
            runner.spawn_child(job, ["x"], "/", None, {})
        return seen["env"]

    def test_review_gets_ttl(self):
        for tid, d in (("t1-a", {"review_of": "t0-x", "title": "Fix"}), ("t1-b", {"title": "Review of X"}),
                       ("t1-c", {"title": "Independent review: X"})):
            self.assertEqual(self.spawn(self.task(tid, **d)).get(VAR), "5m", tid)

    def test_others_get_nothing(self):
        for tid, d in (("t2-a", {"title": "Fix a bug"}), ("t2-b", {"title": "Docs", "req": "REQ-1"}),
                       ("t2-c", {"title": "Token audit", "token_audit": True}), ("t2-d", {"title": "Previewing"})):
            self.assertNotIn(VAR, self.spawn(self.task(tid, **d)), tid)
        self.assertNotIn(VAR, self.spawn(None))             # plain `ccbridge run` job
        self.assertNotIn(VAR, self.spawn("t9-missing"))     # no dossier

    def test_config_empty_disables(self):
        tid = self.task("t3-a", review_of="t0-x")
        self.assertNotIn(VAR, self.spawn(tid, {"review_prompt_cache_ttl": ""}))
        self.assertEqual(self.spawn(tid, {"review_prompt_cache_ttl": "1h"}).get(VAR), "1h")

    def test_config_default_key(self):
        self.assertEqual(config.DEFAULTS["review_prompt_cache_ttl"], "5m")

    def test_existing_value_kept(self):
        tid = self.task("t4-a", review_of="t0-x")
        self.assertEqual(self.spawn(tid, env_ttl="1h").get(VAR), "1h")

    def test_env_keys_report(self):
        rev = sorted(self.spawn(self.task("t5-a", review_of="t0-x")))
        wrk = sorted(self.spawn(self.task("t5-b", title="Fix")))
        print("review job extra env key:", sorted(set(rev) - set(wrk)), "(%d vs %d keys)" % (len(rev), len(wrk)))
        self.assertEqual(set(rev) - set(wrk), {VAR})
        self.assertFalse(set(wrk) - set(rev))


if __name__ == "__main__":
    unittest.main()

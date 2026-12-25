# -*- coding: utf-8 -*-
"""A job and the merge runner do not inherit the caller's telemetry variables (`traceon.clean`): what a traced pane
carries reaches neither Claude Code / beacon nor the merge runner and its suite. Fakes only."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import TaskBase  # noqa: E402

from ccbridge import jobs, mergeq, traceon  # noqa: E402

FAR = "http://192.0.2.1:4318"
INHERITED = dict({k: "1" for k in traceon.NAMES},
                 TRACEPARENT="00-" + "a" * 32 + "-" + "b" * 16 + "-01", TRACESTATE="pane=1", BETA_TRACING_ENDPOINT=FAR,
                 OTEL_METRICS_EXPORTER="otlp", OTEL_EXPORTER_OTLP_ENDPOINT=FAR, OTEL_EXPORTER_OTLP_HEADERS="x=pane",
                 OTEL_RESOURCE_ATTRIBUTES="pane=repo:1", OTEL_LOG_USER_PROMPTS="1")
KEPT = {"CCBRIDGE_TEST_KEPT": "stays"}
FAKE = '''#!{py}
import json, os
with open({log!r}, "a") as f:
    f.write(json.dumps(dict(os.environ)) + "\\n")
for o in ({{"type": "system", "subtype": "init", "model": "m"}},
          {{"type": "result", "subtype": "success", "is_error": False, "result": "ok", "num_turns": 1, "duration_ms": 5}}):
    print(json.dumps(dict(o, session_id="s1")), flush=True)
'''


def telemetry(names):
    return sorted(k for k in names if k.startswith("OTEL_") or k in traceon.NAMES)


class TestInheritedJob(TaskBase):
    def setUp(self):
        super().setUp()
        self.log = self.tmp / "claude-env.jsonl"
        fake = self.tmp / "claude-env"
        fake.write_text(FAKE.format(py=sys.executable, log=str(self.log)))
        fake.chmod(0o755)
        self.env["CCBRIDGE_CLAUDE"] = str(fake)

    def run_env(self):
        self.cc_done("run", "--cwd", str(self.repo), "--prompt", "go", extra_env=dict(INHERITED, **KEPT))
        self.assertEqual(jobs.resolve().status(), "done")
        (env,) = [json.loads(x) for x in self.log.read_text().splitlines()]
        self.assertEqual(env["CCBRIDGE_TEST_KEPT"], "stays")
        return env

    def test_telemetry_inherited_job_receivers_off(self):
        self.assertEqual(telemetry(self.run_env()), [])

    def test_telemetry_inherited_job_receivers_on_gets_only_ccbridges(self):
        self.cc("config", "metrics_otlp_url=http://127.0.0.1:9/api/v1/otlp", "traces_otlp_url=http://127.0.0.1:9")
        env = self.run_env()
        self.assertEqual(env["CLAUDE_CODE_ENABLE_TELEMETRY"], "1")
        for k, v in INHERITED.items():
            if v not in ("1", "otlp"):
                self.assertNotEqual(env.get(k), v, k)
        self.assertNotIn(FAR, json.dumps(env))
        for k in ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_HEADERS", "TRACESTATE", "BETA_TRACING_ENDPOINT",
                  "ENABLE_BETA_TRACING_DETAILED"):
            self.assertNotIn(k, env)
        self.assertEqual(env["OTEL_LOG_USER_PROMPTS"], "0")

    def test_telemetry_inherited_job_beacon_worker(self):
        log = self.tmp / "beacon-env.json"
        self.new_task(None, dict(INHERITED, FAKE_BEACON_ENV=str(log)), "--no-window")
        self.settle_all()
        self.assertEqual(telemetry(json.loads(log.read_text())["names"]), [])


class TestInheritedMerge(TaskBase):
    def test_telemetry_inherited_merge_runner(self):
        seen = []

        class Popen:
            def __init__(self, argv, env=None, **kw):
                seen.append(env)

            def wait(self, timeout=None):
                return 0

        with mock.patch.dict(os.environ, dict(INHERITED, CCBRIDGE_HOME=str(self.tmp / "home"), **KEPT)), \
                mock.patch.object(mergeq.subprocess, "Popen", Popen):
            mergeq.qdir("proj").mkdir(parents=True, exist_ok=True)
            mergeq.spawn("proj")
            self.assertEqual(os.environ["OTEL_RESOURCE_ATTRIBUTES"], "pane=repo:1")       # the caller's own stays
        (env,) = seen
        self.assertEqual(telemetry(env), [])
        self.assertEqual(env["CCBRIDGE_TEST_KEPT"], "stays")


if __name__ == "__main__":
    unittest.main()

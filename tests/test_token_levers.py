# -*- coding: utf-8 -*-
"""Worker-side token levers: the per-task / per-job model (`--model`, config `worker_model`) and the beacon config
every new run gets (`beacon_defaults`, the measured `max_session_context_tokens`: docs/token-costs.md)."""
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import TaskBase  # noqa: E402

from ccbridge import config, jobs, tasks  # noqa: E402


def flag(argv, name):
    return argv[argv.index(name) + 1] if name in argv else None


class TestWorkerModel(TaskBase):
    def started(self, *args, extra_env=None):
        """Start a job, wait for THAT job (ids made in one second sort by title, so `jobs.resolve()` may name the
        previous one) -> the job."""
        out = self.cc(*args, extra_env=extra_env).stdout
        job = jobs.resolve(re.search(r"^job (\S+) started", out, re.M).group(1))
        self.cc("wait", job.id, "--timeout", "120", "--interval", "0.1", check=False)
        if not job.meta.get("resume"):         # a resumed session shares its parent's session id
            self.assertEqual(len([c for c in self.claude_calls() if job.meta["session_id"] in c]), 1)
        return job

    def run_job(self, *more, extra_env=None):
        return self.started("run", "--cwd", str(self.repo), "--prompt", "# x\ndo it", *more, extra_env=extra_env)

    def last_argv(self, job):
        return [c for c in self.claude_calls() if job.meta["session_id"] in c][-1]

    def test_worker_model_run_flag_reaches_claude_and_meta(self):
        out = self.cc("run", "--cwd", str(self.repo), "--prompt", "hi", "--model", "claude-sonnet-5-5").stdout
        self.assertIn("model claude-sonnet-5-5", out)
        job = jobs.resolve(re.search(r"^job (\S+) started", out, re.M).group(1))
        self.cc("wait", job.id, "--timeout", "120", "--interval", "0.1", check=False)
        self.assertEqual(job.meta["model"], "claude-sonnet-5-5")
        argv = self.last_argv(job)
        self.assertEqual(flag(argv, "--model"), "claude-sonnet-5-5")
        self.assertNotIn("--bare", argv)
        self.assertNotIn("bypassPermissions", argv)

    def test_worker_model_unset_passes_no_model_flag(self):
        self.assertNotIn("--model", self.last_argv(self.run_job()))

    def test_worker_model_config_default_and_flag_wins(self):
        self.cc("config", "worker_model=claude-haiku-5-5")
        self.assertEqual(flag(self.last_argv(self.run_job()), "--model"), "claude-haiku-5-5")
        self.assertEqual(flag(self.last_argv(self.run_job("--model", "claude-opus-5-5")), "--model"), "claude-opus-5-5")

    def test_worker_model_env_and_legacy_model_key(self):
        self.cc("config", "model=claude-old-name")
        self.assertEqual(flag(self.last_argv(self.run_job()), "--model"), "claude-old-name")
        job = self.run_job(extra_env={"CCBRIDGE_WORKER_MODEL": "claude-env-model"})
        self.assertEqual(flag(self.last_argv(job), "--model"), "claude-env-model")

    def test_worker_model_resume_keeps_parent_model(self):
        parent = self.run_job("--model", "claude-sonnet-5-5")
        self.cc("config", "worker_model=claude-haiku-5-5")      # a later default does not switch a session
        child = self.started("resume", parent.id, "--prompt", "more")
        self.assertEqual(child.meta["model"], "claude-sonnet-5-5")
        argv = self.claude_calls()[-1]          # the resumed session: same session id as the parent's
        self.assertEqual(flag(argv, "--resume"), parent.meta["session_id"])
        self.assertEqual(flag(argv, "--model"), "claude-sonnet-5-5")

    def test_worker_model_flag_like_name_refused(self):
        p = self.cc("run", "--cwd", str(self.repo), "--prompt", "hi", "--model=--bare", check=False)
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("--model", p.stderr)
        self.assertEqual(list(self.home.glob("jobs/*/meta.json")), [])
        p = self.cc("config", "worker_model=-x", check=False)
        self.assertNotEqual(p.returncode, 0)
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--model", "two words", check=False)
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertEqual(tasks.all_tasks(), [])

    def test_worker_model_bad_name_with_race_refused_before_the_race(self):
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--race", "2", "--model", "two words", check=False)
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("--model", p.stderr)
        self.assertNotIn("race ", p.stdout + p.stderr)        # refused before a race was written or announced
        self.assertEqual(list((self.home / "races").glob("*.json")), [])
        self.assertEqual(tasks.all_tasks(), [])

    def test_worker_model_task_new_stored_passed_shown_and_kept_by_continue(self):
        env = {"FAKE_BEACON_SCENARIO": "ask"}
        t, _ = self.new_task(None, env, "--model", "claude-sonnet-5-5")
        self.assertEqual(t.data["model"], "claude-sonnet-5-5")
        p = self.tick(extra_env=env)
        self.assertIn("model claude-sonnet-5-5", p.stdout)                    # the board line
        self.settle(t)
        watch = [json.loads(x) for x in self.beacon_log.read_text().splitlines() if x.startswith('["watch"')]
        self.assertEqual(flag(watch[-1], "--model"), "claude-sonnet-5-5")
        self.assertIn("model claude-sonnet-5-5", self.cc("task", "show", t.id).stdout)
        self.cc("config", "worker_model=claude-haiku-5-5")
        self.cc("answer", t.id, "1", "Ada", "--why", "spec: Ve answered name = Ada")
        self.cc("task", "continue", t.id, extra_env=env)
        t = tasks.resolve(t.id)
        self.assertEqual(t.last_job.meta["model"], "claude-sonnet-5-5")
        self.tick(extra_env=env)
        watch = [json.loads(x) for x in self.beacon_log.read_text().splitlines() if x.startswith('["watch"')]
        self.assertEqual(flag(watch[-1], "--model"), "claude-sonnet-5-5")

    def test_worker_model_config_default_for_task(self):
        self.cc("config", "worker_model=claude-haiku-5-5")
        t, _ = self.new_task()
        self.assertEqual(t.data["model"], "claude-haiku-5-5")
        self.assertEqual(t.last_job.meta["model"], "claude-haiku-5-5")
        self.tick()

    def test_worker_model_unit_resolution(self):
        cfg = dict(config.DEFAULTS)
        self.assertEqual(config.worker_model(cfg), "")
        cfg["model"] = "old"
        self.assertEqual(config.worker_model(cfg), "old")
        cfg["worker_model"] = "new"
        self.assertEqual(config.worker_model(cfg), "new")
        self.assertEqual(config.worker_model(cfg, "given"), "given")
        for bad in ("--bare", "a b", 3):
            with self.assertRaises(ValueError):
                config.check_model(bad)


class TestBeaconDefaults(TaskBase):
    def inits(self):
        return [json.loads(x) for x in self.beacon_log.read_text().splitlines() if x.startswith('["init"')]

    def sets_of(self, argv):
        return [argv[i + 1] for i, a in enumerate(argv) if a == "--set"]

    def default_item(self):
        v = config.DEFAULTS["beacon_defaults"]["max_session_context_tokens"]
        return f"max_session_context_tokens={v}"

    def test_beacon_defaults_default_value_is_set(self):
        self.assertIsInstance(config.DEFAULTS["beacon_defaults"]["max_session_context_tokens"], int)
        self.assertLess(config.DEFAULTS["beacon_defaults"]["max_session_context_tokens"], 300000)

    def test_beacon_defaults_applied_to_a_new_task_run(self):
        self.new_task()
        self.tick()
        self.assertIn(self.default_item(), self.sets_of(self.inits()[0]))

    def test_beacon_defaults_set_overrides(self):
        self.new_task(None, None, "--set", "max_session_context_tokens=99000")
        self.tick()
        sets = self.sets_of(self.inits()[0])
        self.assertIn("max_session_context_tokens=99000", sets)
        self.assertEqual([s for s in sets if s.startswith("max_session_context_tokens=")],
                         ["max_session_context_tokens=99000"])

    def test_beacon_defaults_from_config(self):
        self.cc("config", 'beacon_defaults={"max_session_context_tokens": 120000, "verify_timeout": 200}')
        self.new_task()
        self.tick()
        sets = self.sets_of(self.inits()[0])
        self.assertIn("max_session_context_tokens=120000", sets)
        self.assertIn("verify_timeout=200", sets)
        self.assertNotIn(self.default_item(), sets)

    def test_beacon_defaults_empty_config_adds_nothing(self):
        self.cc("config", "beacon_defaults={}")
        self.new_task()
        self.tick()
        self.assertFalse([s for s in self.sets_of(self.inits()[0]) if s.startswith("max_session_context_tokens=")])

    def test_beacon_defaults_bare_beacon_job_and_plan(self):
        self.cc_done("beacon", "--cwd", str(self.repo), "--checklist", str(self.ck))
        self.assertIn(self.default_item(), self.sets_of(self.inits()[-1]))
        self.cc("plan", "new", "--checklist", str(self.ck), "--workdir", str(self.repo))
        sets = self.sets_of(self.inits()[-1])
        self.assertIn(self.default_item(), sets)
        self.assertIn("verify_timeout=600", sets)

    def test_beacon_defaults_invalid_refused(self):
        for bad in ('beacon_defaults=[1]', 'beacon_defaults={"a=b": 1}'):
            p = self.cc("config", bad, check=False)
            self.assertNotEqual(p.returncode, 0, bad)

    def test_beacon_defaults_unit_items(self):
        cfg = dict(config.DEFAULTS, beacon_defaults={"a": 1, "b": "x", "c": True})
        self.assertEqual(config.beacon_default_sets(cfg), ("a=1", "b=x", "c=true"))


if __name__ == "__main__":
    unittest.main()

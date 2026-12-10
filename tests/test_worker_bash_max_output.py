"""worker_bash_max_output: "bashOutputMaxChars" in the worker `--settings` JSON (`worker_sandbox.worker_settings`)."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_worker_mcp import Base  # noqa: E402
from ccbridge import config, runner, worker_sandbox  # noqa: E402

KEY = "bashOutputMaxChars"


class BashMaxOutput(Base):
    def settings(self, repo="/x/work-ai-guard", **cfgkv):
        cfg = dict(config.load(), **cfgkv)
        orig = config.load
        config.load = lambda *a, **k: cfg
        try:
            return json.loads(worker_sandbox.worker_settings(False, repo=repo))
        finally:
            config.load = orig

    def test_bash_max_output_listed_repo_gets_key_keeps_others(self):
        s = self.settings(worker_bash_max_output={"work-ai-guard": 8000})
        self.assertEqual(s[KEY], 8000)
        self.assertTrue(s["permissions"]["deny"])

    def test_bash_max_output_other_repo_or_none_absent(self):
        self.assertEqual(config.load()["worker_bash_max_output"], {})
        cap = {"work-ai-guard": 8000}
        for repo in ("/x/ccbridge", None, ""):
            self.assertNotIn(KEY, self.settings(repo, worker_bash_max_output=cap), repo)
        self.assertNotIn(KEY, self.settings())

    def test_bash_max_output_bad_value_refused_at_validate(self):
        for bad in (-5, 0, 3999, 128001, True, "8000", 1.5, None, [8000]):
            with self.assertRaises(SystemExit, msg=bad):
                config.validate(dict(config.load(), worker_bash_max_output={"r": bad}))
        with self.assertRaises(SystemExit):
            config.validate(dict(config.load(), worker_bash_max_output=8000))
        for ok in (4000, 128000):
            config.validate(dict(config.load(), worker_bash_max_output={"r": ok}))
            self.assertEqual(worker_sandbox.bash_max_chars("/a/r", {"worker_bash_max_output": {"r": ok}}), ok)
        self.assertEqual(worker_sandbox.bash_max_chars("/a/r", {"worker_bash_max_output": {"r": 5}}), 0)

    def test_bash_max_output_no_env_var_trimmed_or_not(self):
        for trim in (True, False):
            env = runner.mcp_env(self.meta(), dict(config.load(), worker_mcp_trim=trim,
                                                   worker_bash_max_output={"proj": 8000}))
            self.assertNotIn("BASH_MAX_OUTPUT_LENGTH", env)

    def test_bash_max_output_claude_command_and_settings_file_per_repo(self):
        cfg = dict(config.load(), worker_bash_max_output={self.proj.name: 8000})
        orig = config.load
        config.load = lambda *a, **k: cfg
        try:
            for trim in (True, False):
                c = dict(cfg, worker_mcp_trim=trim)
                for repo, want in ((str(self.proj), 8000), ("/elsewhere/other", None)):
                    argv, extra = self.argvs(self.meta(repo=repo), c)
                    for a in (argv, extra):
                        got = json.loads(a[a.index("--settings") + 1]).get(KEY)
                        self.assertEqual(got, want, (trim, repo))
            for repo, want in ((str(self.proj), 8000), ("/elsewhere/other", None)):
                path = str(self.proj / f"s{want}.json")
                worker_sandbox.write_worker_settings(path, False, "hook", repo)
                self.assertEqual(json.loads(Path(path).read_text()).get(KEY), want)
        finally:
            config.load = orig

    def test_bash_max_output_single_job_without_repo_uses_cwd(self):
        c = dict(config.load(), worker_bash_max_output={self.proj.name: 8000})
        orig = config.load
        config.load = lambda *a, **k: c
        try:
            argv, extra = self.argvs(self.meta(), c)       # a run / beacon job: cwd, no "repo"
            for a in (argv, extra):
                self.assertEqual(json.loads(a[a.index("--settings") + 1]).get(KEY), 8000)
        finally:
            config.load = orig


if __name__ == "__main__":
    unittest.main()

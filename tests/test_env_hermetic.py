# -*- coding: utf-8 -*-
"""The suite is hermetic against the variables ccbridge and beacon set for their children (`hermetic_env`): it passes
when it runs as a beacon verify through ccbridge's ledger helper (an inherited CCBRIDGE_KILL_TAG) or inside a worker
session (BEACON_RUN, BEACON_WATCHDOG, CLAUDECODE), because `tests/conftest.py` scrubs them before any test runs."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import hermetic_env  # noqa: E402
import tmp_owner  # noqa: E402

# what a verify / worker run hands the suite (values that break a test which passes them on)
INHERITED = {
    "CCBRIDGE_KILL_TAG": "0123456789abcdef0123456789abcdef",
    "BEACON_RUN": "/nonexistent/run", "BEACON_WATCHDOG": "1", "CLAUDECODE": "1",
    "BEACON_CANDIDATE": "inherited", "BEACON_API_URL": "http://127.0.0.1:9/inherited",
    "BEACON_API_KEY": "bk-inherited", "BEACON_API_KEY_FILE": "/nonexistent/key",
    "ANTHROPIC_API_KEY": "sk-inherited",
    "CCBRIDGE_HOME": "/nonexistent/home", "CCBRIDGE_TEST_RACE_DIR": "/nonexistent/race",
    "CCBRIDGE_LEDGER_TIMEOUT": "1", "CCBRIDGE_MAX_PARALLEL": "1", "CCBRIDGE_PERMISSION_MODE": "plan",
}
# a representative subset: the ledger-orphan class (the kill tag), the verify-environment checks (BEACON_API_URL,
# BEACON_RUN / BEACON_WATCHDOG, PYTHONPATH = beacon_home) and a task start (CCBRIDGE_TEST_RACE_DIR, the worker guard)
SUBSET = ["tests/test_ledger_orphan.py::TestLedgerOrphanR2",
          "tests/test_problem_cmds.py::TestCheckRound2::test_orch_check_env_task_is_the_workers",
          "tests/test_problem_cmds.py::TestCheckRound2::test_orch_check_env_plan_is_the_helpers",
          "tests/test_allow_desktop.py::TestFlag::test_other_worker_has_none_and_is_denied_the_tools"]


class TestEnvHermetic(unittest.TestCase):
    def test_env_hermetic_subset_passes_with_inherited_variables(self):
        """The subset, run by pytest with those variables (and PYTHONPATH = a beacon_home) inherited, passes."""
        pp = os.environ.get("PYTHONPATH")
        env = dict(os.environ, **INHERITED,
                   PYTHONPATH=str(TESTS / "fake_beacon") + (os.pathsep + pp if pp else ""))
        p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *SUBSET], cwd=ROOT,
                           env=env, capture_output=True, text=True, timeout=600)
        self.assertEqual(p.returncode, 0, p.stdout[-4000:] + p.stderr[-2000:])
        self.assertIn(" passed", p.stdout)

    def test_env_hermetic_none_left_in_this_process(self):
        """Whatever this pytest inherited, the tests started without those variables and without a beacon_home on
        PYTHONPATH or sys.path (the environment conftest left, before earlier tests set their own CCBRIDGE_HOME)."""
        self.assertIsNotNone(hermetic_env.AT_START, "tests/conftest.py did not scrub the environment")
        start, path = hermetic_env.AT_START
        self.assertEqual([k for k in start if hermetic_env.scrubbed(k)], [])
        self.assertFalse([e for e in start.get("PYTHONPATH", "").split(os.pathsep) if hermetic_env.is_beacon_home(e)])
        self.assertFalse([e for e in path if hermetic_env.is_beacon_home(e)])

    def test_hermetic_claude_config_is_a_temporary_dir_for_the_whole_suite(self):
        """The tests start with CLAUDE_CONFIG_DIR = a temporary directory, whatever was inherited, so no project folder
        is ever looked up under the real ~/.claude."""
        from ccbridge import termlaunch, termrepos
        start = hermetic_env.AT_START[0]
        cfg = os.path.realpath(start.get("CLAUDE_CONFIG_DIR", ""))
        self.assertEqual(cfg, os.path.join(tmp_owner.RUN, hermetic_env.CLAUDE_DIR))
        self.assertEqual(os.path.dirname(tmp_owner.RUN), os.path.realpath(tempfile.gettempdir()))
        with mock.patch.dict(os.environ, start, clear=True):
            self.assertEqual(os.path.realpath(termlaunch._claude_config_dir()), cfg)
            self.assertEqual(os.path.realpath(termrepos.claude_projects()), os.path.join(cfg, "projects"))

    def test_env_hermetic_scrub_keeps_the_rest(self):
        """`scrub` drops exactly those variables and the beacon_home entries; other variables and entries stay."""
        fake = str(TESTS / "fake_beacon")
        env = dict(INHERITED, PYTHONPATH=os.pathsep.join([fake, "/opt/keep"]), HOME="/h", FAKE_BEACON_LOG="x",
                   BEACON_OTHER="kept")
        path = [fake, "/opt/keep"]
        gone = hermetic_env.scrub(env, path)
        self.assertEqual(env, {"PYTHONPATH": "/opt/keep", "HOME": "/h", "FAKE_BEACON_LOG": "x", "BEACON_OTHER": "kept"})
        self.assertEqual(path, ["/opt/keep"])
        self.assertEqual(set(gone), set(INHERITED) | {"PYTHONPATH"})
        only = {"PYTHONPATH": fake}
        hermetic_env.scrub(only)
        self.assertEqual(only, {})                 # nothing left: PYTHONPATH removed, not set empty (= cwd)


if __name__ == "__main__":
    unittest.main()

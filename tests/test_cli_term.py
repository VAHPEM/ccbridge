"""`ccbridge term prompt` / `ccbridge term argv` (`ccbridge.cli_term`): the generated instructions, a pane's argv and
cwd as JSON, env key names only (never values), usage errors, the worker guard on `argv` (it writes state).
Hermetic: scratch CCBRIDGE_HOME / CLAUDE_CONFIG_DIR, fake claude."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from a_shell import SHELL  # noqa: E402
from ccbridge import cli, termlaunch  # noqa: E402

FAKE_CLAUDE = str(ROOT / "tests" / "fake_claude.py")


class CliTermTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.home = t / "ccb"
        self.repo = t / "proj"
        self.repo.mkdir()
        self.env = {"CCBRIDGE_HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(t / "claude-config"),
                    "CCBRIDGE_CLAUDE": FAKE_CLAUDE, "SHELL": SHELL}
        self.envp = mock.patch.dict(os.environ, self.env)
        self.envp.start()

    def tearDown(self):
        self.envp.stop()
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(list(argv))
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def test_term_reexported(self):
        self.assertTrue(callable(cli.cmd_term))

    def test_term_prompt_prints_instructions(self):
        rc, out, _ = self.run_cli("term", "prompt", str(self.repo), "--pane", "2")
        self.assertEqual(rc, 0)
        self.assertEqual(out, termlaunch.build_prompt(str(self.repo), 2))
        self.assertIn("orchestrator pane **2** of up to 6", out)
        rc, out, _ = self.run_cli("term", "prompt", str(self.repo))
        self.assertIn("pane **1** of up to 6", out)

    def test_term_prompt_bad_pane_or_repo(self):
        rc, _, _ = self.run_cli("term", "prompt", str(self.repo), "--pane", "0")
        self.assertEqual(rc, 2)
        rc, _, err = self.run_cli("term", "prompt", str(self.repo / "missing"))
        self.assertEqual(rc, 2)
        self.assertIn("not a directory", err)

    def test_term_argv_claude_pane_json_without_env_values(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-secret-value"}):
            rc, out, _ = self.run_cli("term", "argv", str(self.repo), "1")
        self.assertEqual(rc, 0)
        d = json.loads(out)
        self.assertEqual(set(d), {"argv", "cwd", "env_removed", "env_added"})
        self.assertEqual(d["argv"][0], FAKE_CLAUDE)
        self.assertIn("--session-id", d["argv"])
        self.assertEqual(d["cwd"], str(self.repo))
        self.assertIn("ANTHROPIC_API_KEY", d["env_removed"])
        self.assertIn("CCBRIDGE_TERM_PANE", d["env_added"])
        self.assertNotIn("CCBRIDGE_TERM_TOKEN", d["env_added"])
        self.assertNotIn("sk-secret-value", out)

    def test_term_argv_shell_pane_and_fresh(self):
        rc, out, _ = self.run_cli("term", "argv", str(self.repo), "0")
        self.assertEqual(json.loads(out)["argv"], [SHELL, "-l"])
        _, out, _ = self.run_cli("term", "argv", str(self.repo), "3")
        first = json.loads(out)["argv"]
        _, out, _ = self.run_cli("term", "argv", str(self.repo), "3", "--fresh")
        second = json.loads(out)["argv"]
        sid = lambda a: a[a.index("--session-id") + 1]      # noqa: E731
        self.assertNotEqual(sid(first), sid(second))

    def test_term_argv_bad_input(self):
        self.assertEqual(self.run_cli("term", "argv", str(self.repo), "4")[0], 2)
        rc, _, err = self.run_cli("term", "argv", str(self.repo / "nope"), "1")
        self.assertEqual(rc, 2)
        self.assertIn("not a directory", err)

    def test_term_argv_refused_inside_worker(self):
        with mock.patch.dict(os.environ, {"BEACON_WATCHDOG": "1"}):
            rc, out, err = self.run_cli("term", "argv", str(self.repo), "1")
        self.assertEqual(rc, 2)
        self.assertIn("refused", err)
        self.assertFalse((self.home / "term" / "sessions.json").exists())

    def test_term_prompt_subprocess(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        p = subprocess.run([sys.executable, "-m", "ccbridge", "term", "prompt", str(self.repo), "--pane", "1"],
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("orchestrator", p.stdout.lower())


if __name__ == "__main__":
    unittest.main()

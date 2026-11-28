# -*- coding: utf-8 -*-
"""`ccbridge repo new|list|rename` (`cli_repo`, over `termrepos`). Hermetic: a temporary home under /tmp
(CCBRIDGE_HOME, CLAUDE_CONFIG_DIR, HOME); never the real ~/.ccbridge, ~/.claude or ~."""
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
from ccbridge import cli, termrepos  # noqa: E402


class TestCliRepo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="crp", dir="/tmp")
        t = Path(os.path.realpath(self.tmp))
        self.t, self.home, self.work = t, t / "h", t / "w"
        self.work.mkdir()
        self.envp = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home), "HOME": str(t),
                                                 "CLAUDE_CONFIG_DIR": str(t / "cl")})
        self.envp.start()
        for var in ("CCBRIDGE_TERM_PANE", "CLAUDECODE", "BEACON_WATCHDOG"):
            os.environ.pop(var, None)

    def tearDown(self):
        self.envp.stop()
        subprocess.run(["rm", "-rf", self.tmp])

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(list(argv))
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def test_cli_repo_reexported_and_help(self):
        self.assertIs(cli.cmd_repo, __import__("ccbridge.cli_repo", fromlist=["x"]).cmd_repo)
        p = subprocess.run([sys.executable, "-m", "ccbridge", "repo", "--help"], cwd=str(ROOT),
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0)
        for op in ("new", "list", "rename"):
            self.assertIn(op, p.stdout)

    def test_cli_repo_new_list_rename(self):
        rc, out, _ = self.run_cli("repo", "new", "--parent", str(self.work))
        self.assertEqual(rc, 0)
        path = str(self.work / "new-repository")
        self.assertEqual(out.strip(), f"created new-repository: {path}")
        rc, out, _ = self.run_cli("repo", "list")
        self.assertEqual(out, f"new-repository\t{path}\n")
        rc, out, _ = self.run_cli("repo", "list", "--json")
        self.assertEqual([{k: r[k] for k in ("name", "path")} for r in json.loads(out)],
                         [{"name": "new-repository", "path": path}])
        rc, out, _ = self.run_cli("repo", "rename", "new-repository", "my-app")
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), f"renamed {path} -> {self.work / 'my-app'}")
        self.assertTrue((self.work / "my-app").is_dir())

    def test_cli_repo_new_default_parent_home(self):
        rc, out, _ = self.run_cli("repo", "new")
        self.assertEqual(rc, 0)
        self.assertTrue((self.t / "new-repository" / ".git").is_dir())

    def test_cli_repo_list_empty(self):
        rc, out, _ = self.run_cli("repo", "list")
        self.assertEqual((rc, out.strip()), (0, "no Terminal repos registered (ccbridge repo new)"))

    def test_cli_repo_errors_exit_2(self):
        self.run_cli("repo", "new", "--parent", str(self.work))
        rc, _, err = self.run_cli("repo", "rename", "new-repository", "Bad_Name")
        self.assertEqual(rc, 2)
        self.assertIn("kebab-case", err)
        rc, _, err = self.run_cli("repo", "new", "--parent", str(self.work / "missing"))
        self.assertEqual(rc, 2)
        self.assertIn("not a directory", err)
        rc, _, _ = self.run_cli("repo", "rename", "new-repository")
        self.assertEqual(rc, 2)

    def test_cli_repo_writes_refused_inside_worker(self):
        self.run_cli("repo", "new", "--parent", str(self.work))
        with mock.patch.dict(os.environ, {"BEACON_WATCHDOG": "1"}):
            rc, _, err = self.run_cli("repo", "new", "--parent", str(self.work))
            self.assertEqual(rc, 2)
            self.assertIn("refused", err)
            rc, _, err = self.run_cli("repo", "rename", "new-repository", "x")
            self.assertEqual(rc, 2)
            rc, out, _ = self.run_cli("repo", "list")           # reading stays allowed
            self.assertEqual(rc, 0)
        self.assertFalse((self.work / "new-repository-2").exists())
        self.assertTrue((self.work / "new-repository").exists())

    def test_cli_repo_rename_detached_message(self):
        self.run_cli("repo", "new", "--parent", str(self.work))
        with mock.patch.object(termrepos, "rename", return_value={"name": "x", "path": "/n/x", "old_path": "/n/y",
                                                                  "detached": True}) as m:
            rc, out, _ = self.run_cli("repo", "rename", "new-repository", "x")
        self.assertEqual(rc, 0)
        m.assert_called_once_with("new-repository", "x")
        self.assertIn("after this command returns", out)


if __name__ == "__main__":
    unittest.main()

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
        for op in ("add", "new", "list", "rename"):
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
        self.assertEqual((rc, out.strip()), (0, "no Terminal repos registered (ccbridge repo add or ccbridge repo new)"))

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

    def _git(self, *args, cwd=None):
        subprocess.run(["git", "-c", "user.name=Ve", "-c", "user.email=t@example.com", *args],
                       cwd=cwd, check=True, capture_output=True, text=True)

    def _git_repo(self, name):
        d = self.work / name
        d.mkdir(parents=True, exist_ok=True)
        self._git("init", "-q", str(d))
        return d

    def test_cli_repo_add_and_already_listed(self):
        a, b = self._git_repo("a"), self._git_repo("b")
        rc, out, _ = self.run_cli("repo", "add", str(a), str(b))
        self.assertEqual((rc, out), (0, f"added a: {a}\nadded b: {b}\n"))
        rc, out, _ = self.run_cli("repo", "add", str(a))
        self.assertEqual((rc, out), (0, f"already listed a: {a}\n"))
        rc, out, _ = self.run_cli("repo", "list")
        self.assertEqual(sorted(out.splitlines()), [f"a\t{a}", f"b\t{b}"])

    def test_cli_repo_add_one_bad_registers_nothing(self):
        a = self._git_repo("a")
        plain = self.work / "plain"
        plain.mkdir()
        rc, _, err = self.run_cli("repo", "add", str(a), str(plain))
        self.assertEqual(rc, 2)
        self.assertIn(str(plain), err)
        rc, out, _ = self.run_cli("repo", "list")
        self.assertIn("no Terminal repos registered", out)

    def test_cli_repo_add_subfolder_and_worktree_refused(self):
        a = self._git_repo("a")
        (a / "sub").mkdir()
        self._git("commit", "-q", "--allow-empty", "-m", "init", cwd=str(a))
        wt = self.work / "wt"
        self._git("worktree", "add", "-q", str(wt), cwd=str(a))
        for bad in (str(a / "sub"), str(wt)):
            rc, _, err = self.run_cli("repo", "add", bad)
            self.assertEqual(rc, 2, bad)
            self.assertIn(bad, err)
        rc, out, _ = self.run_cli("repo", "list")
        self.assertIn("no Terminal repos registered", out)

    def test_cli_repo_add_refused_inside_worker(self):
        a = self._git_repo("a")
        with mock.patch.dict(os.environ, {"BEACON_WATCHDOG": "1"}):
            rc, _, err = self.run_cli("repo", "add", str(a))
            self.assertEqual(rc, 2)
            self.assertIn("refused", err)
        rc, out, _ = self.run_cli("repo", "list")
        self.assertIn("no Terminal repos registered", out)

    def test_cli_repo_add_empty_git_dir_refused(self):
        fake = self.work / "fake"
        (fake / ".git").mkdir(parents=True)
        rc, _, err = self.run_cli("repo", "add", str(fake))
        self.assertEqual(rc, 2)
        self.assertIn(str(fake), err)
        rc, out, _ = self.run_cli("repo", "list")
        self.assertIn("no Terminal repos registered", out)

    def test_cli_repo_add_submodule_reason(self):
        a, sup = self._git_repo("a"), self._git_repo("super")
        self._git("commit", "-q", "--allow-empty", "-m", "init", cwd=str(a))
        self._git("-c", "protocol.file.allow=always", "submodule", "--quiet", "add", str(a), "sub", cwd=str(sup))
        rc, _, err = self.run_cli("repo", "add", str(sup / "sub"))
        self.assertEqual(rc, 2)
        self.assertIn(".git is a file", err)
        self.assertIn("submodule", err)

    def test_cli_repo_add_empty_path_refused(self):
        here = self._git_repo("here")
        cwd = os.getcwd()
        os.chdir(str(here))
        try:
            rc, _, err = self.run_cli("repo", "add", "")
        finally:
            os.chdir(cwd)
        self.assertEqual(rc, 2)
        self.assertIn("empty path", err)
        rc, out, _ = self.run_cli("repo", "list")
        self.assertIn("no Terminal repos registered", out)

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

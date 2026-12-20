# -*- coding: utf-8 -*-
"""G-9b T42: the repo-test snapshot's scratch (<worktree>/tmp/repo-test/) is never committed by `task finish`: the
folder ignores itself, `commit_exclude` leaves it unstaged and teardown removes it."""
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import plugin_checkouts  # noqa: E402
from mast_task_bases import WIRES, RepoTestBase  # noqa: E402

from ccbridge import orch_finish, tasks, worktree  # noqa: E402
mast_repotest = plugin_checkouts.mast("mast_repotest")

REPO_TEST = {"mast_auto": {"on": True, "repo_test": {"hosts": ["kali"]}}}
IDENT = {"name": "t", "email": "t@x"}


def git(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(("git", "-c", "user.name=t", "-c", "user.email=t@x") + args, cwd=str(cwd), env=env,
                          capture_output=True, text=True, timeout=60, check=True).stdout


def snapshot(wd, base):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    for who in ("AUTHOR", "COMMITTER"):                  # a new machine has no git identity
        env.update({f"GIT_{who}_NAME": IDENT["name"], f"GIT_{who}_EMAIL": IDENT["email"]})
    p = subprocess.run(["/bin/sh", "-c", mast_repotest.snapshot_cmd(base)], cwd=str(wd), env=env,
                       capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout + p.stderr
    return p.stdout.strip().splitlines()[-1]


class TestScratch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.wd = self.tmp / "wt"
        self.wd.mkdir()
        git(self.wd, "init", "-q")            # no ignore rule for tmp/
        (self.wd / "a.py").write_text("x = 1\n")
        git(self.wd, "add", "a.py")
        git(self.wd, "commit", "-qm", "base")
        self.base = git(self.wd, "rev-parse", "HEAD").strip()
        self.scratch = self.wd / "tmp" / "repo-test"

    def plant(self, rel="tmp/repo-test/x.tar"):
        p = self.wd / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("tar\n")
        return p

    def task(self, data=REPO_TEST):
        return types.SimpleNamespace(id="t0000-000000-scratch", data=dict(data, workdir=str(self.wd)))

    def test_repo_test_scratch_snapshot_leaves_status_clean(self):
        (self.wd / "a.py").write_text("x = 2\n")
        first = snapshot(self.wd, self.base)
        self.assertEqual(git(self.wd, "status", "--porcelain", "--untracked-files=all"), " M a.py\n")
        snapshot(self.wd, self.base)                                        # a second run in the same folder works
        self.assertTrue((self.scratch / f"{first}.tar").is_file())

    def test_repo_test_scratch_never_in_finish_commit(self):
        self.plant()                                          # no .gitignore: the second guard alone
        (self.wd / "a.py").write_text("x = 2\n")
        skip = orch_finish.commit_exclude(str(self.wd), REPO_TEST)
        worktree.commit_all(str(self.wd), "task", IDENT, exclude=skip)
        self.assertEqual(git(self.wd, "show", "--name-only", "--format=", "HEAD").split(), ["a.py"])

    def test_repo_test_scratch_only_for_repo_test_tasks(self):
        self.plant()
        self.assertEqual(orch_finish.commit_exclude(str(self.wd), {}), [])
        self.assertEqual(orch_finish.strip_mast(self.task({})), [])
        self.assertTrue((self.scratch / "x.tar").exists())

    def test_repo_test_scratch_teardown_removes_folder_and_empty_tmp(self):
        self.plant()
        out = orch_finish.strip_mast(self.task())
        self.assertFalse((self.wd / "tmp").exists())
        self.assertIn("removed the repo-test scratch", "\n".join(out))

    def test_repo_test_scratch_teardown_keeps_other_tmp_files(self):
        self.plant()
        other = self.plant("tmp/mine.txt")
        orch_finish.strip_mast(self.task())
        self.assertFalse(self.scratch.exists())
        self.assertTrue(other.exists())

    def test_repo_test_scratch_teardown_does_not_follow_links(self):
        outside = self.tmp / "outside"
        (outside / "repo-test").mkdir(parents=True)
        (outside / "repo-test" / "keep").write_text("k\n")
        os.symlink(str(outside), str(self.wd / "tmp"))                    # tmp/ itself linked
        self.assertIn("tmp is a symlink", "\n".join(orch_finish.strip_mast(self.task())))
        self.assertTrue((outside / "repo-test" / "keep").exists())
        os.unlink(str(self.wd / "tmp"))
        (self.wd / "tmp").mkdir()
        os.symlink(str(outside), str(self.scratch))                       # the scratch folder linked
        orch_finish.strip_mast(self.task())
        self.assertFalse(os.path.lexists(str(self.scratch)))
        self.assertTrue((outside / "repo-test" / "keep").exists())

    def test_repo_test_scratch_teardown_error_is_a_line_not_a_failure(self):
        self.plant()
        with mock.patch.object(worktree, "git", side_effect=subprocess.TimeoutExpired("git", 1)):
            self.assertIn("left: ", "\n".join(orch_finish.strip_mast(self.task())))
        self.assertTrue(self.scratch.exists())

    def test_repo_test_scratch_teardown_keeps_tracked_files(self):
        self.plant("tmp/repo-test/fixture")
        git(self.wd, "add", "-f", "tmp/repo-test/fixture")
        git(self.wd, "commit", "-qm", "tracked")
        self.assertIn("tracks files", "\n".join(orch_finish.strip_mast(self.task())))
        self.assertTrue((self.scratch / "fixture").exists())


class TestScratchFinish(RepoTestBase):
    @WIRES
    def test_repo_test_scratch_finish_no_commit_removes_worktree(self):
        repo = self.git_repo()
        (repo / "dirty.txt").write_text("Ve's\n")             # dirty checkout: the task gets a worktree
        t, p = self.rt_task("--hold", "kali", "--repo-test", "kali", repo=repo)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.wait_job(t)
        t = tasks.resolve(t.id)
        wd = Path(t.data["workdir"])
        self.assertTrue(t.data.get("worktree"))
        (wd / "work.txt").unlink()                            # the fake worker's change: nothing else is left
        scratch = wd / "tmp" / "repo-test"
        scratch.mkdir(parents=True)
        (scratch / "x.tar").write_text("tar\n")              # as T37c's: made without the self-ignore
        p = self.cc("task", "finish", t.id, "--no-commit", "--force")
        self.assertIn("removed the repo-test scratch", p.stdout)
        self.assertFalse(wd.exists(), p.stdout)


if __name__ == "__main__":
    unittest.main()

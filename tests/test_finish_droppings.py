# -*- coding: utf-8 -*-
"""C1: untracked files other tools drop into a checkout (`finish_exclude`, default `.codex/`, `AGENTS.md`,
`.agents/`) are never staged by a finish commit and are named in finish's output; a tracked file of the same
name is committed as usual; a worktree holding only such droppings is still removed after the merge; nothing
outside the task's worktree / checkout is deleted."""
import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import TaskBase, git  # noqa: E402

from ccbridge import config, tasks, worktree  # noqa: E402


def drop(where):
    (where / ".codex").mkdir()
    (where / ".codex" / "state.json").write_text("{}\n")
    (where / ".agents" / "skills" / "x").mkdir(parents=True)
    (where / ".agents" / "skills" / "x" / "SKILL.md").write_text("---\nname: x\n---\n")
    (where / "AGENTS.md").write_text("# agents\n")


class TestFinishDroppings(TaskBase):
    def reviewed(self, *more):
        t, _ = self.new_task(None, None, *more)
        self.tick()
        self.assertEqual(t.status(), "review")
        return t

    def as_worker(self, t, *paths):
        """Make `paths` (already written) the worker's: the task's last job ends after them (a checkout-mode
        finish refuses a change made later, by mtime or ctime, which no utime can backdate:
        tests/test_checkout_finish.py)."""
        assert all(os.path.lexists(p) for p in paths)
        time.sleep(0.05)
        tasks.resolve(t.id).last_job.update(ended_ts=time.time())

    def head_files(self, ref="HEAD"):
        return git("ls-tree", "-r", "--name-only", ref, cwd=self.repo).split()

    def assert_not_committed(self, files):
        for f in (".codex/state.json", ".agents/skills/x/SKILL.md", "AGENTS.md"):
            self.assertNotIn(f, files)

    def test_finish_droppings_checkout_not_committed_and_named(self):
        t = self.reviewed("--worktree", "no")
        drop(self.repo)
        out = self.cc("task", "finish", t.id).stdout
        files = self.head_files()
        self.assertIn("work.txt", files)
        self.assert_not_committed(files)
        self.assertIn("not committed (finish_exclude, other tools' untracked files): .agents/, .codex/, AGENTS.md",
                      out)
        # left in place, untracked: nothing deleted in Ve's checkout
        self.assertTrue((self.repo / ".codex" / "state.json").exists())
        self.assertTrue((self.repo / "AGENTS.md").exists())
        self.assertTrue((self.repo / ".agents" / "skills" / "x" / "SKILL.md").exists())
        self.assertEqual(tasks.resolve(t.id).status(), "done")

    def test_finish_droppings_worktree_merged_without_them_and_removed(self):
        t = self.reviewed("--worktree", "yes")
        wt = Path(t.data["workdir"])
        self.assertNotEqual(wt, self.repo)
        drop(wt)
        out = self.cc("task", "finish", t.id).stdout
        files = self.head_files()
        self.assertIn("work.txt", files)                  # merged into main
        self.assert_not_committed(files)
        self.assertIn("AGENTS.md", out)
        self.assertFalse(wt.exists())                      # only droppings left: the worktree is still removed
        self.assertNotIn(t.data["branch"], git("branch", "--list", cwd=self.repo))
        self.assertFalse((self.repo / "AGENTS.md").exists())     # nothing appeared in the checkout

    def test_finish_droppings_tracked_same_name_is_committed(self):
        (self.repo / "AGENTS.md").write_text("Ve's tracked agents file\n")
        (self.repo / ".agents").mkdir()
        (self.repo / ".agents" / "keep.md").write_text("tracked\n")
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "tracked agents", cwd=self.repo)
        t = self.reviewed("--worktree", "no")
        (self.repo / "AGENTS.md").write_text("Ve's tracked agents file\nedited by the task\n")
        (self.repo / ".agents" / "new.md").write_text("added by the task\n")
        self.as_worker(t, self.repo / "AGENTS.md", self.repo / ".agents" / "new.md")
        out = self.cc("task", "finish", t.id).stdout
        self.assertIn("edited by the task", git("show", "HEAD:AGENTS.md", cwd=self.repo))
        self.assertIn(".agents/new.md", self.head_files())   # a directory with tracked files is not a dropping
        self.assertNotIn("finish_exclude", out)

    def test_finish_droppings_configurable(self):
        self.cc("config", 'finish_exclude=["notes-tool/", "TOOL.md"]')
        t = self.reviewed("--worktree", "no")
        (self.repo / "notes-tool").mkdir()
        (self.repo / "notes-tool" / "a.txt").write_text("x\n")
        (self.repo / "TOOL.md").write_text("x\n")
        (self.repo / "AGENTS.md").write_text("no longer excluded\n")
        self.as_worker(t, self.repo / "AGENTS.md")
        out = self.cc("task", "finish", t.id).stdout
        files = self.head_files()
        self.assertNotIn("notes-tool/a.txt", files)
        self.assertNotIn("TOOL.md", files)
        self.assertIn("AGENTS.md", files)
        self.assertIn("TOOL.md, notes-tool/", out)

    def test_finish_droppings_config_validated(self):
        p = self.cc("config", 'finish_exclude="AGENTS.md"', check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(config.DEFAULTS["finish_exclude"], [".codex/", "AGENTS.md", ".agents/"])

    def test_finish_droppings_helper_ignores_unsafe_and_ignored(self):
        (self.repo / ".gitignore").write_text(".env\nAGENTS.md\n")
        (self.repo / "AGENTS.md").write_text("ignored: never staged anyway\n")
        (self.repo / ".codex").mkdir()
        (self.repo / ".codex" / "s").write_text("x\n")
        got = worktree.untracked_droppings(self.repo, [".codex/", "AGENTS.md", "../x", "/abs/", ""])
        self.assertEqual(got, [".codex/"])

    def test_finish_droppings_symlinked_dir_not_committed(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "secret").write_text("not ours\n")
        t = self.reviewed("--worktree", "no")
        os.symlink(outside, self.repo / ".codex")             # another tool's dir, as a symlink
        self.assertEqual(worktree.untracked_droppings(self.repo, [".codex/"]), [".codex"])
        out = self.cc("task", "finish", t.id).stdout
        files = self.head_files()
        self.assertIn("work.txt", files)
        self.assertNotIn(".codex", files)
        self.assertIn("finish_exclude", out)
        self.assertTrue((outside / "secret").exists())           # nothing outside the checkout touched
        self.assertTrue(os.path.islink(self.repo / ".codex"))

    def test_finish_droppings_frozen_source_validated(self):
        self.assertNotEqual(self.cc("config", "frozen_source=5", check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()

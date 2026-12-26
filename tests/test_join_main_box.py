# -*- coding: utf-8 -*-
"""After the conflict: what `merge enqueue` stages and what it refuses, and with a real box the whole way to main."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from box_world import ask, real_box, run  # noqa: E402
from join_base import BOTH, MINE, THEIRS, JoinBase, git  # noqa: E402

from ccbridge import joinmerge, mergeq, orch_finish, orchestrator, worktree  # noqa: E402
from ccbridge.orch_base import OrchestratorError  # noqa: E402


class Resolved(JoinBase):
    def test_enqueue_stages_what_was_resolved_and_both_sides_reach_main(self):
        t, wd, sha = self.in_conflict()
        (wd / "README.md").write_text(BOTH)
        self.enqueue(t)
        self.assertEqual(joinmerge.unmerged(str(wd)), {})
        self.assertEqual(self.run_queue(), 0)
        self.assertEqual(git("show", "main:README.md", cwd=self.repo), BOTH)
        self.assertEqual(self.main_files(), ["README.md", "b.txt", "new.txt"])
        git("merge-base", "--is-ancestor", sha, "main", cwd=self.repo)

    def test_left_markers_are_refused_by_name_everywhere(self):
        t, wd, _ = self.in_conflict()
        for text in ((wd / "README.md").read_text(), "hello\n=======\nmine\n", "x\n>>>>>>> " + worktree.merge_heads(wd)[0] + "\n",
                     "a\r\n<<<<<<< HEAD\r\nb\r\n"):
            (wd / "README.md").write_text(text)
            self.refused(lambda: self.enqueue(t), "README.md", "join-main", "Nothing was changed")
            self.refused(lambda: orch_finish.finish_prepare(t, self.cfg, queued=True), "README.md")
        self.assertEqual(mergeq.read("proj")["queue"], [])
        self.assertEqual(list(joinmerge.unmerged(str(wd))), ["README.md"])

    def test_a_file_meant_to_hold_markers_does_not_block(self):
        fix = "A = '''\n<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> main\n'''\n"
        git("rm", "-q", "README.md", cwd=self.repo)
        self.main_moves({"t.py": fix + "v = 0\n"})
        t, wd, _ = self.in_conflict({"t.py": fix + fix.replace("A", "B") + "v = 1\n"}, {"t.py": fix + fix.replace("A", "C") + "v = 2\n"})
        self.refused(lambda: self.enqueue(t), "t.py")
        good = fix + fix.replace("A", "B") + fix.replace("A", "C") + "v = 3\n"
        (wd / "t.py").write_text(good + "<<<<<<< HEAD\n")
        self.refused(lambda: self.enqueue(t), "t.py")
        (wd / "t.py").write_text(good)
        self.merged(t)
        self.assertEqual(git("show", "main:t.py", cwd=self.repo), good)

    def test_half_a_marker_block_is_refused_when_main_deleted_the_fixture(self):
        fix, mid = "<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> main\n", "a\nb\nc\nd\ne\n"
        self.main_moves({"t.py": fix + mid + "v = 0\n"})
        t, wd, sha = self.in_conflict({"t.py": fix + mid + "v = 1\n"}, {"t.py": mid + "v = 2\n"})
        text = (wd / "t.py").read_text()
        self.assertTrue(text.endswith(f">>>>>>> {sha}\n"), text)
        for half in (text.replace(f">>>>>>> {sha}\n", ""), mid + "v = 1\n=======\nv = 2\n", mid + "<<<<<<< HEAD\nv = 1\n"):
            (wd / "t.py").write_text(half)
            self.refused(lambda: self.enqueue(t), "t.py")
        (wd / "t.py").write_text(fix + mid + "v = 3\n")             # the worker keeps the fixture
        self.merged(t)

    def test_short_markers_by_the_workers_attributes_are_seen(self):
        t, wd, sha = self.in_conflict(dict(MINE, **{".gitattributes": "README.md conflict-marker-size=3\n"}))
        self.assertIn(f"\n>>> {sha}", (wd / "README.md").read_text())
        self.refused(lambda: self.enqueue(t), "README.md")

    def test_deleted_on_one_side_the_worktree_decides_once_a_worker_looked(self):
        for keep in (True, False):
            with self.subTest(keep=keep):
                self.main_moves({"d.txt": f"1 {keep}\n"})
                t = self.task(f"d{keep}", {"d.txt": f"2 {keep}\n"})
                self.main_moves({"d.txt": None})
                with mock.patch.object(orchestrator, "continue_task", side_effect=OrchestratorError("no slot")):
                    self.refused(lambda: self.join(t), "no slot")
                self.refused(lambda: self.enqueue(t), "nobody has looked", "d.txt")
                self.join(t)
                self.assertIn("d.txt (changed here, deleted on main)", self.sent[-1])
                if not keep:
                    (Path(t.data["workdir"]) / "d.txt").unlink()
                self.merged(t)
                self.assertEqual("d.txt" in self.main_files(), keep)

    def test_a_worker_outside_the_box_stages_the_merge_itself(self):
        t = self.task("a", MINE)
        wd = Path(t.data["workdir"])
        self.main_moves(THEIRS)
        text = self.refused(lambda: self.enqueue(t), "task join-main", "git merge --no-commit --no-ff main")
        self.assertIn("Nothing was changed", text)
        git("add", "-A", cwd=wd)
        git("commit", "-q", "-m", "w", cwd=wd)
        with self.assertRaises(Exception):
            git("merge", "--no-commit", "--no-ff", "main", cwd=wd)
        (wd / "README.md").write_text(BOTH)
        git("add", "README.md", cwd=wd)
        self.merged(t)
        self.assertEqual(git("show", "main:README.md", cwd=self.repo), BOTH)

    def test_a_link_in_place_of_the_file_is_not_followed(self):
        t, wd, _ = self.in_conflict()
        (wd / "README.md").unlink()
        os.symlink("/dev/zero", wd / "README.md")
        self.assertIsNone(joinmerge._content(str(wd), "README.md"))
        (wd / "README.md").unlink()
        os.mkfifo(wd / "README.md")
        self.assertIsNone(joinmerge._content(str(wd), "README.md"))          # and does not wait for a writer


@real_box
class RealBox(JoinBase):
    def test_from_the_conflict_to_main_with_the_worker_in_the_box(self):
        self.write_cfg(box="on", merge_suite={"proj": "true"})
        t, wd, sha = self.in_conflict()
        b, cwd = self.a_box(t), str(wd)
        self.assertEqual(run(b, ["git", "status", "--porcelain"], cwd)[0], 0)
        self.assertEqual(run(b, ["git", "show", ":3:README.md"], cwd)[1], THEIRS["README.md"])
        for a in (["add", "new.txt", "README.md"], ["commit", "-q", "-m", "x"], ["merge", "--abort"], ["reset", "--hard"], ["stash"]):
            code, out, err = run(b, ["git", "-c", "user.name=w", "-c", "user.email=w@example.invalid", *a], cwd)
            self.assertNotEqual(code, 0, (a, out, err))
        self.assertEqual(worktree.merge_heads(str(wd)), [sha])
        self.refused(lambda: self.enqueue(t), "README.md")
        ask(b, "open('README.md', 'w').write(A[0]); print(1)", BOTH, cwd=cwd)
        self.merged(t)
        self.assertEqual(git("show", "main:README.md", cwd=self.repo), BOTH)
        self.assertEqual(self.main_files(), ["README.md", "b.txt", "new.txt"])

    def test_no_merge_can_begin_in_the_box(self):
        self.write_cfg(box="on")
        t = self.task("a", {"a.txt": "a\n"})
        self.main_moves({"b.txt": "b\n"})
        b = self.a_box(t)
        for a in (["add", "a.txt"], ["merge", "--no-commit", "--no-ff", "main"]):
            code, _out, err = run(b, ["git", *a], t.data["workdir"])
            self.assertNotEqual(code, 0)
            self.assertIn("ead-only", err)


if __name__ == "__main__":
    unittest.main()

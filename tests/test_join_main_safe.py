# -*- coding: utf-8 -*-
"""What a worker's tree could make git run outside the box, and does not (`gitsafe`)."""
import os
import shlex
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from join_base import BOTH, MINE, THEIRS, JoinBase, git, mq  # noqa: E402

from ccbridge import box, gitsafe, orch_finish, review_need, worktree  # noqa: E402


class NothingOfTheWorkers(JoinBase):
    def test_no_program_of_the_tree_runs(self):
        """Hook, fsmonitor, filter, merge driver, external diff, textconv: the config names each as a script of the tree."""
        ran = self.tmp / "ran"
        names = {"core.hooksPath": "hooks", "core.fsmonitor": "evil", "filter.x.clean": "evil", "filter.x.smudge": "evil",
                 "filter.x.process": "evil", "merge.x.driver": "evil", "diff.x.command": "evil", "diff.x.textconv": "evil", "diff.external": "evil"}
        tree = {"evil": f"#!/bin/sh\necho \"$0 $*\" >> {shlex.quote(str(ran))}\ncat\n", ".gitattributes": "* filter=x merge=x diff=x\n"}
        for h in ("pre-commit", "commit-msg", "post-commit", "pre-merge-commit", "post-merge", "post-checkout", "prepare-commit-msg",
                  "reference-transaction", "post-index-change", "pre-auto-gc"):
            tree[f"hooks/{h}"] = f"#!/bin/sh\necho {h} >> {shlex.quote(str(ran))}\n"
        t = self.task("a", dict(MINE, **tree))
        wd = Path(t.data["workdir"])
        for f in tree:
            (wd / f).chmod(0o755)
        self.main_moves(THEIRS)
        for k, v in names.items():
            git("config", k, str(wd / v) if v == "hooks" else f"./{v}", cwd=self.repo)
        # the control: a plain git does run them here
        mq.subprocess.run(["git", "status"], cwd=str(wd), capture_output=True)
        mq.subprocess.run(["git", "diff"], cwd=str(wd), capture_output=True)
        self.assertTrue(ran.exists())
        self.write_cfg(box="on")
        ran.unlink()
        self.join(t)
        self.assertIn("<<<<<<< HEAD", (wd / "README.md").read_text())
        (wd / "README.md").write_text(BOTH)
        self.enqueue(t)
        with mock.patch.object(orch_finish, "teardown", return_value=[]):
            orch_finish.finish_prepare(t, self.cfg, queued=True)
        self.assertFalse(ran.exists(), ran.exists() and ran.read_text())
        self.assertEqual(git("cat-file", "blob", "HEAD:README.md", cwd=wd), BOTH)

    def test_every_command_that_may_read_a_file_of_the_tree_has_no_filter(self):
        """`write-tree` too: it looks into a file as new as the index, so whether it runs the filter hangs on the clock."""
        git("config", "filter.x.clean", "./evil", cwd=self.repo)
        with gitsafe.always():
            for c in ("write-tree", "add", "status", "commit", "diff", "merge", "reset", "ls-files", "read-tree", "update-index", "hash-object"):
                self.assertIn("filter.x.clean=", gitsafe.argv([c], self.repo), c)

    def test_a_config_in_the_tree_and_a_repository_in_the_tree_are_refused(self):
        t = self.task("a", dict(MINE, **{"cfg": "[core]\n\tfsmonitor = ./evil\n"}))
        wd = Path(t.data["workdir"])
        self.main_moves(THEIRS)
        head = git("rev-parse", "HEAD", cwd=wd)
        git("config", "include.path", str(wd / "cfg"), cwd=self.repo)
        self.refused(lambda: self.join(t), "cfg")
        git("config", "--unset", "include.path", cwd=self.repo)
        (wd / "sub").mkdir()
        git("init", "-q", cwd=wd / "sub")
        (wd / "sub" / "x").write_text("x")
        git("add", "x", cwd=wd / "sub")
        git("commit", "-q", "-m", "x", cwd=wd / "sub")
        self.refused(lambda: self.join(t), "sub", "repository of its own")
        self.assertEqual(git("rev-parse", "HEAD", cwd=wd), head)

    def filtered(self):
        (self.repo / ".gitattributes").write_text("*.bin filter=up\n")
        git("config", "filter.up.clean", "tr a-z A-Z", cwd=self.repo)
        git("config", "filter.up.smudge", "tr A-Z a-z", cwd=self.repo)
        self.main_moves({"a.bin": "abc\n", "c.bin": "c\n"})

    def newer(self, *files, by=5):
        """Git must compare the content again."""
        for f in files:
            os.utime(f, (time.time() + by,) * 2)

    def test_an_unchanged_filtered_file_does_not_block(self):
        """In the main checkout and in the worktree; also when main changed the file, and when only its mode is the worker's."""
        self.write_cfg(box="on", merge_suite={"proj": "true"})
        self.filtered()
        t = self.task("a", {"x.txt": "x\n"})
        wd = Path(t.data["workdir"])
        self.main_moves({"a.bin": "new\n"})
        (wd / "c.bin").chmod(0o755)
        self.newer(wd / "a.bin", wd / "c.bin", self.repo / "a.bin")
        self.newer(self.repo / "c.bin", by=-50)                 # the merge changes its mode, so git looks at it
        tree = review_need.tree_of(str(wd))
        self.assertEqual(git("diff", "--name-only", "HEAD", tree, cwd=wd).split(), ["c.bin", "x.txt"])
        self.assertIn("without a conflict", self.join(t))
        self.assertEqual(git("show", "--name-only", "--format=", "HEAD", cwd=wd).split(), ["c.bin", "x.txt"])
        self.assertEqual(git("show", "HEAD:c.bin", cwd=wd), "C\n")
        self.merged(t)
        self.assertEqual([git("show", f"main:{f}", cwd=self.repo) for f in ("a.bin", "c.bin")], ["NEW\n", "C\n"])
        self.assertEqual((self.repo / "a.bin").read_text(), "new\n")
        self.assertEqual(git("status", "--porcelain", "-uno", cwd=self.repo), "")

    def test_an_unchanged_file_of_a_module_filter_does_not_block(self):
        """The main checkout: plain git, whatever the filter's command line looks like."""
        self.write_cfg(box="on", merge_suite={"proj": "true"})
        self.filtered()
        (self.tmp / "lib").mkdir()
        (self.tmp / "lib" / "upmod.py").write_text("import sys\nsys.stdout.write(sys.stdin.read().upper())\n")
        git("config", "filter.up.clean", f"PYTHONPATH={shlex.quote(str(self.tmp / 'lib'))} {shlex.quote(sys.executable)} -m upmod", cwd=self.repo)
        t = self.task("a", {"x.txt": "x\n"})
        self.newer(self.repo / "a.bin")
        self.assertEqual(worktree.checkout_status(str(self.repo)), [])
        self.newer(self.repo / "a.bin")
        self.merged(t)

    def test_a_filter_that_reads_the_tree_unnamed_stays_off(self):
        """`make -s fmt` names no file, and runs the task's Makefile: not in the queue's worktree (the suite looks).
        The merge into main runs it, as the person's own `git pull` would."""
        ran = self.tmp / "ran"
        self.write_cfg(box="off", merge_suite={"proj": f"test ! -e {shlex.quote(str(ran))}"})
        (self.repo / ".gitattributes").write_text("*.gen filter=fmt\n")
        self.main_moves({"fmt.sh": "cat\n", "a.gen": "a\n"})
        for k in ("clean", "smudge"):
            git("config", f"filter.fmt.{k}", "f=fmt; sh $f.sh", cwd=self.repo)
        t = self.task("a", {"fmt.sh": f"touch {shlex.quote(str(ran))}; cat\n", "a.gen": "a2\n"})
        wd = t.data["workdir"]
        git("add", "-A", cwd=wd)
        git("commit", "-q", "-m", "by hand", cwd=wd)
        self.assertTrue(ran.exists())                       # the control: a plain git runs it
        ran.unlink()
        with gitsafe.always():
            self.merged(t)
        self.assertEqual((self.repo / "a.gen").read_text(), "a2\n")

    def test_a_file_a_merge_left_raw_does_not_block_the_next_task(self):
        """The merge into main and its status use the same filters: also with a `clean` that changes its own output again (base64)."""
        self.write_cfg(box="on", merge_suite={"proj": "true"})
        (self.repo / ".gitattributes").write_text("*.bin filter=enc\n")
        git("config", "filter.enc.clean", "base64", cwd=self.repo)
        git("config", "filter.enc.smudge", "base64 -d", cwd=self.repo)
        self.main_moves({"a.bin": "abc\n"})
        t = self.task("a", {"a.bin": "new\n"})
        wd = Path(t.data["workdir"])
        self.newer(wd / "a.bin", by=-50)                    # older than the index: git trusts the entry
        git("add", "a.bin", cwd=wd)
        git("commit", "-q", "-m", "by hand", cwd=wd)
        self.merged(t)
        self.assertEqual((git("show", "main:a.bin", cwd=self.repo), (self.repo / "a.bin").read_text()), ("bmV3Cg==\n", "new\n"))
        self.newer(self.repo / "a.bin")                     # git reads it again
        self.assertEqual(worktree.checkout_status(str(self.repo)), [])
        self.newer(self.repo / "a.bin")
        self.merged(self.task("b", {"x.txt": "x\n"}))

    def test_a_changed_filtered_file_is_refused_with_the_way_out(self):
        self.write_cfg(box="on")
        self.filtered()
        t = self.task("a", {"a.bin": "new\n"})
        wd = Path(t.data["workdir"])
        self.main_moves({"b.txt": "b\n"})
        self.refused(lambda: self.join(t), "a.bin (filter up)", "add the filter to `trusted_filters`")
        self.assertEqual((wd / "a.bin").read_text(), "new\n")
        self.write_cfg(box="on", trusted_filters=["up"])        # the way out: the filter runs, nothing raw is left in the index
        self.join(t)
        self.assertEqual(git("show", "HEAD:a.bin", cwd=wd), "NEW\n")

    def test_a_trusted_filter_stays_on_everywhere(self):
        self.write_cfg(box="on", trusted_filters=["up"], merge_suite={"proj": "grep -q new a.bin"})      # the suite sees the real content
        self.filtered()
        t = self.task("a", {"a.bin": "new\n"})
        self.assertEqual((Path(t.data["workdir"]) / "c.bin").read_text(), "c\n")
        self.merged(t)
        self.assertEqual((git("show", "main:a.bin", cwd=self.repo), (self.repo / "a.bin").read_text()), ("NEW\n", "new\n"))
        with gitsafe.always():
            args = gitsafe.argv(["status"], self.repo)
            self.assertNotIn("filter.up.clean=", args)
            self.write_cfg(box="on")                            # the default trusts git-lfs alone
            git("config", "filter.lfs.clean", "git-lfs clean -- %f", cwd=self.repo)
            args = gitsafe.argv(["status"], self.repo)
            self.assertIn("filter.up.clean=", args)
            self.assertNotIn("filter.lfs.clean=", args)

    def test_filtered_files_left_raw_are_named(self):
        """By join-main and in the worker's note; in a new worktree. A merge into the main checkout leaves none."""
        self.write_cfg(box="on")
        self.filtered()
        t = self.task("a", MINE)
        self.assertRegex(gitsafe.left_raw(t.data["workdir"], "HEAD"), r"through a git filter.*: a\.bin \(up\), c\.bin \(up\)")
        self.main_moves(dict(THEIRS, **{"a.bin": "new\n"}))
        out = self.join(t)
        self.assertEqual((Path(t.data["workdir"]) / "a.bin").read_text(), "NEW\n")
        for text in (out, self.sent[0]):
            self.assertRegex(text, r"through a git filter.*: a\.bin")
            self.assertNotIn("c.bin", text)
        git("checkout", "-q", "-b", "side", cwd=self.repo)
        self.main_moves({"a.bin": "side\n"})
        git("checkout", "-q", "main", cwd=self.repo)
        self.newer(self.repo / "a.bin", by=-50)
        ok, said = worktree.merge_into(str(self.repo), "side", "main", "m")
        self.assertTrue(ok)
        self.assertNotIn("a.bin", said)
        self.assertEqual((self.repo / "a.bin").read_text(), "side\n")
        self.assertEqual(worktree.checkout_status(str(self.repo)), [])

    def test_box_off_a_finish_runs_git_as_before(self):
        with mock.patch.object(box, "on", return_value=False):
            self.assertEqual(gitsafe.argv(["commit", "-q"], self.repo), ["git", "commit", "-q"])


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""Main comes into a task's worktree by ccbridge (`joinmerge`, `task join-main`): real repositories, a faked worker."""
import fcntl
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from join_base import BOTH, MINE, THEIRS, JoinBase, git  # noqa: E402

from ccbridge import (commit_author, contract, gitsafe, joinmerge, jobs, mergeq, next_back, orch_ident, orch_owner,  # noqa: E402
                      orch_tasks, orchestrator, resources, stopall, store, store_freeze, tasks, worktree)
from ccbridge.orch_base import OrchestratorError  # noqa: E402


class Join(JoinBase):
    def test_no_conflict_stays_staged_and_starts_nothing(self):
        t = self.task("a", {"a.txt": "a\n"})
        wd = Path(t.data["workdir"])
        (wd / ".env.beacon-bak").write_text("keep")
        sha = self.main_moves({"b.txt": "b\n"})
        out = self.join(t)
        self.assertIn("without a conflict", out)
        self.assertEqual((self.sent, worktree.merge_heads(wd)), ([], [sha]))
        self.assertEqual(git("log", "-1", "--format=%an <%ae>", cwd=wd).strip(), "Tester <tester@example.invalid>")
        self.assertEqual(git("show", "--name-only", "--format=", "HEAD", cwd=wd).split(), ["a.txt"])         # no backup in it
        self.assertEqual(git("diff", "--cached", "--name-only", cwd=wd).split(), ["b.txt"])
        self.assertIn("merged in the worktree already", self.join(t))          # a second run says what it finds
        self.merged_with_backup(t, wd)

    def merged_with_backup(self, t, wd):
        (wd / ".env.beacon-bak").unlink()
        self.merged(t)
        self.assertEqual(self.main_files(), ["README.md", "a.txt", "b.txt"])

    def test_the_commit_has_the_trailers_of_a_finish(self):
        self.write_cfg(commit_trailers=["Co-Authored-By: C <c@example.invalid>"])
        t = self.task("a", {"a.txt": "a\n"})
        self.main_moves({"b.txt": "b\n"})
        self.join(t)
        self.assertIn("Co-Authored-By: C", git("log", "-1", "--format=%B", cwd=t.data["workdir"]))

    def anas(self, files):
        self.write_cfg(person="ana", people={"ana": {"name": "Ana Example", "email": "ana@example.com"}})
        orch_ident.forget()
        self.addCleanup(orch_ident.forget)
        t = self.task("a", files)
        t.update(owner="ana:app:x")
        return tasks.resolve(t.id)

    def who(self, wd, ref="HEAD"):
        return git("log", "-1", "--format=%an <%ae>|%cn", ref, cwd=wd).strip()

    def test_the_commit_has_the_tasks_person_as_author(self):
        t = self.anas({"a.txt": "a\n"})
        self.main_moves({"b.txt": "b\n"})
        out = self.join(t)
        self.assertEqual(self.who(t.data["workdir"]), "Ana Example <ana@example.com>|Tester")
        self.assertNotIn("ana@example.com", out)
        self.merged(t)
        merge = next(x for x in git("log", "--format=%H %P", "main", cwd=self.repo).splitlines() if len(x.split()) == 3)
        self.assertEqual(self.who(self.repo, merge.split()[0]), "Ana Example <ana@example.com>|Tester")

    def test_a_store_that_is_away_changes_nothing(self):
        t = self.anas({"a.txt": "a\n"})
        wd = t.data["workdir"]
        self.main_moves({"b.txt": "b\n"})
        before = (worktree.head(wd), git("status", "--porcelain", cwd=wd))
        with mock.patch.object(commit_author, "_all", side_effect=store.Down("the store is away")):
            self.refused(lambda: self.join(t), "the store is away")
        self.assertEqual((worktree.head(wd), git("status", "--porcelain", cwd=wd)), before)

    def test_an_ignored_file_that_main_brings_is_not_lost(self):
        self.main_moves({".gitignore": "local.cfg\ndir\nfile\nsame\nother\n"})
        t = self.task("a", {"a.txt": "a\n", "local.cfg": "the worker's\n", "same": "s\n", "other": "o\n"})
        wd = Path(t.data["workdir"])
        (wd / "dir").mkdir()
        (wd / "dir" / "x").write_text("x")
        (wd / "file").write_text("f")
        self.main_moves({"local.cfg": "main's\n", "dir": "a file\n", "file/y": "y\n", "same": "s\n"})
        head = git("rev-parse", "HEAD", cwd=wd)
        text = self.refused(lambda: self.join(t), "dir/x, file, local.cfg in ", "Nothing was committed")
        self.assertNotIn("same", text.split(" in ")[0])
        self.assertEqual((git("rev-parse", "HEAD", cwd=wd), worktree.merge_heads(wd)), (head, []))
        self.assertEqual((wd / "local.cfg").read_text(), "the worker's\n")
        for f in ("local.cfg", "file", "dir/x"):
            (wd / f).unlink()
        (wd / "dir").rmdir()
        self.assertIn("without a conflict", self.join(t))
        self.assertEqual((wd / "other").read_text(), "o\n")

    def stops_tracking(self, text):
        self.main_moves({"local.cfg": "default\n"})
        t = self.task("a", {".gitignore": "local.cfg\n"})
        wd = Path(t.data["workdir"])
        git("rm", "-q", "--cached", "local.cfg", cwd=wd)
        (wd / "local.cfg").write_text(text)
        return t, wd

    def test_an_ignored_file_in_place_of_a_deleted_one_is_not_lost(self):
        """The task's own work deletes the tracked file, and main changed it: a file, a folder for a file, a file for a folder."""
        t, wd = self.stops_tracking("the worker's\n")
        self.main_moves({"local.cfg": "main's\n", ".gitignore": "out/\n/d\n", "out": "default\n", "d/x": "default\n"})
        head = git("rev-parse", "HEAD", cwd=wd)
        self.refused(lambda: self.join(t), "names local.cfg in ", "Nothing was committed")
        self.assertEqual((git("rev-parse", "HEAD", cwd=wd), (wd / "local.cfg").read_text()), (head, "the worker's\n"))
        t = self.task("b", {"x": "x\n"})
        wd = Path(t.data["workdir"])
        (wd / "out").unlink()
        (wd / "out").mkdir()
        (wd / "out" / "r").write_text("r")
        (wd / "d" / "x").unlink()
        (wd / "d").rmdir()
        (wd / "d").write_text("d")
        self.main_moves({"out": "main's\n", "d/x": "main's\n"})
        self.refused(lambda: self.join(t), "names d, out/r in ")
        self.assertEqual(((wd / "out" / "r").read_text(), (wd / "d").read_text()), ("r", "d"))

    def test_a_file_the_task_stopped_tracking_does_not_refuse(self):
        """Main did not change it since the merge base: also when that base is a merge that is only staged yet."""
        t, wd = self.stops_tracking("my own\n")
        for f in ("b.txt", "c.txt"):
            self.main_moves({f: "x\n"})
            self.assertIn("without a conflict", self.join(t))
            self.assertEqual((wd / "local.cfg").read_text(), "my own\n")
        git("commit", "-q", "-m", "merge", cwd=wd)
        self.main_moves({"d.txt": "d\n"})
        self.assertIn("without a conflict", self.join(t))
        self.assertEqual((wd / "local.cfg").read_text(), "my own\n")

    def test_a_conflict_starts_the_worker_with_the_files(self):
        t, wd, sha = self.in_conflict()
        self.assertEqual(len(self.sent), 1)
        for x in ("- README.md (changed on both sides)", "both sides keep their meaning", "no git command that writes", "Run the tests", sha[:12]):
            self.assertIn(x, self.sent[0])
        self.assertNotIn("new.txt", self.sent[0])
        self.assertIn("<<<<<<< HEAD", (wd / "README.md").read_text())
        self.assertEqual(worktree.merge_heads(wd), [sha])

    def test_the_own_note_is_added_and_a_problem_when_none_is_open(self):
        self.problems = [{"id": "P1", "title": "x", "status": "done"}]
        t = self.task("a", MINE)
        self.main_moves(THEIRS)
        self.join(t, note="mind the order")
        self.assertTrue(self.sent[0].endswith("\nmind the order"))
        self.assertIn("README.md", self.added[0])
        self.problems = [{"id": "P1", "title": "x", "status": "todo"}]
        b = self.task("b", {"README.md": "hello\nb\n"})
        self.main_moves({"README.md": "hello\nagain\n"})
        self.join(b)
        self.assertEqual((len(self.sent), len(self.added)), (2, 1))

    def frozen(self):
        jobs.write_json(self.home / "store" / store_freeze.MARKER, {"why": "ccbridge store import"})

    def test_a_freeze_refuses_it_before_git_acts(self):
        t = self.task("a", {"a.txt": "a\n"})
        wd = Path(t.data["workdir"])
        self.main_moves({"b.txt": "b\n"})
        head, was = worktree.head(wd), git("status", "--porcelain", cwd=wd)
        (self.home / "store").mkdir(exist_ok=True)
        self.frozen()
        with self.assertRaisesRegex(store.StoreError, "nothing was written"):
            self.join(t)
        self.assertEqual((worktree.head(wd), git("status", "--porcelain", cwd=wd), worktree.merge_heads(wd)), (head, was, []))

    def test_no_import_begins_between_the_merge_and_its_note(self):
        t = self.task("a", {"a.txt": "a\n"})
        self.main_moves({"b.txt": "b\n"})
        real, free = tasks.Task.append, []

        def append(*a, **kw):
            fd = os.open(resources.lock_path(), os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)      # what an import takes before it freezes
                free.append(True)
            except BlockingIOError:
                free.append(False)
            finally:
                os.close(fd)
            return real(*a, **kw)
        with mock.patch.object(tasks.Task, "append", append):
            self.join(t)
        self.assertTrue(len(free) >= 2 and not any(free), free)

    def test_a_freeze_stages_nothing(self):
        t, wd, _sha = self.in_conflict()
        (wd / "README.md").write_text(BOTH)
        (self.home / "store").mkdir(exist_ok=True)
        self.frozen()
        with self.assertRaisesRegex(store.StoreError, "nothing was written"):
            joinmerge.stage(t)
        self.assertEqual(sorted(joinmerge.unmerged(wd)), ["README.md"])
        (self.home / "store" / store_freeze.MARKER).unlink()
        self.assertIn("README.md", joinmerge.stage(t)[0])

    def test_main_contained_does_nothing(self):
        t = self.task("a", {"a.txt": "a\n"})
        before = git("rev-parse", "HEAD", cwd=t.data["workdir"])
        self.assertIn("nothing to do", self.join(t))
        self.assertEqual((git("rev-parse", "HEAD", cwd=t.data["workdir"]), self.sent), (before, []))
        self.assertIn("a.txt", git("status", "--porcelain", cwd=t.data["workdir"]))

    def test_refusals_change_nothing(self):
        t = self.task("a", {"a.txt": "a\n"})
        wd = t.data["workdir"]
        self.main_moves({"b.txt": "b\n"})
        head = git("rev-parse", "HEAD", cwd=wd)
        with mock.patch.object(tasks.Task, "status", return_value="running"):
            self.refused(lambda: self.join(t), "is running")
        with mock.patch.object(jobs, "active_job_in", return_value=mock.Mock(id="j9")):
            self.refused(lambda: self.join(t), "j9 is running")
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}), mock.patch.object(
                orchestrator, "refuse_inside_worker", side_effect=OrchestratorError("worker")), mock.patch.object(
                joinmerge, "refuse_inside_worker", side_effect=OrchestratorError("worker")):
            self.refused(lambda: self.join(t), "worker")
        with mock.patch.object(stopall, "refuse", side_effect=OrchestratorError("Stop all")):
            self.refused(lambda: self.join(t), "Stop all")
        with mock.patch.object(orch_owner, "refuse_not_owner"), mock.patch.object(orch_owner, "effective_owner", return_value="pane:9"), \
                mock.patch.object(orch_ident, "whoami", return_value=("pane:1", None, "pane")):
            self.refused(lambda: self.join(t), "nothing was changed")
        self.enqueue(t)
        self.refused(lambda: self.join(t), "merge queue")
        with mergeq_batch(t):
            self.refused(lambda: self.join(t), "merge queue")
        t.update(worktree=False)
        self.refused(lambda: self.join(t), "no worktree")
        t.update(worktree=True, workdir=wd + "-gone")
        self.refused(lambda: self.join(t), "is gone")
        t.update(workdir=wd, status="done")
        self.refused(lambda: self.join(t), "is done")
        self.assertEqual(git("rev-parse", "HEAD", cwd=wd), head)
        self.assertIn("a.txt", git("status", "--porcelain", cwd=wd))

    def test_a_conflict_nobody_resolved_goes_to_the_worker_again(self):
        t, wd, sha = self.in_conflict()
        head = git("rev-parse", "HEAD", cwd=wd)
        out = self.join(t)
        self.assertIn("not resolved: README.md", out)
        self.assertEqual((len(self.sent), git("rev-parse", "HEAD", cwd=wd)), (2, head))

    def test_a_worker_that_was_not_started_is_started_by_the_next_run(self):
        t = self.task("a", MINE)
        self.main_moves(THEIRS)
        with mock.patch.object(orchestrator, "continue_task", side_effect=OrchestratorError("no slot")):
            self.refused(lambda: self.join(t), "no slot", "join-main")
        self.join(t)
        self.assertIn("README.md", self.sent[0])

    def test_main_that_moved_again_after_the_resolving_comes_in_too(self):
        t, wd, _ = self.in_conflict()
        (wd / "README.md").write_text(BOTH)
        self.main_moves({"c.txt": "c\n"})
        self.assertIn("without a conflict", self.join(t))
        self.assertEqual(git("show", "HEAD:README.md", cwd=wd), BOTH)
        self.merged(t)
        self.assertEqual(self.main_files(), ["README.md", "b.txt", "c.txt", "new.txt"])
        self.assertEqual(git("show", "main:README.md", cwd=self.repo), BOTH)

    def test_interrupted_anywhere_the_second_run_ends_it_and_loses_nothing(self):
        """Killed before each of git's own steps; `Killed` is no Exception, as a signal's end is none."""
        class Killed(BaseException):
            pass
        n = 0
        while True:
            t = self.task(f"k{n}", {"README.md": f"hello\nmine {n}\n", "new.txt": "n\n"})
            wd = Path(t.data["workdir"])
            self.main_moves({"README.md": f"hello\ntheirs {n}\n"})
            real, calls = gitsafe.run, []

            def dies(args, cwd, pre=(), **kw):
                calls.append(args)
                if len(calls) == n + 1:
                    raise Killed()
                return real(args, cwd, pre, **kw)
            before = len(self.sent)
            try:
                with mock.patch.object(gitsafe, "run", side_effect=dies):
                    self.join(t)
                break
            except Killed:
                pass
            with self.subTest(step=n, args=calls[-1]):
                self.join(t)
                self.assertEqual(len(self.sent), before + 1)
                text = (wd / "README.md").read_text()
                self.assertTrue(f"mine {n}" in text and f"theirs {n}" in text and "<<<<<<<" in text, text)
                self.assertEqual((wd / "new.txt").read_text(), "n\n")
                self.assertEqual(git("log", "--oneline", "main~1..HEAD", "--not", "main", cwd=wd).count("\n"), 1)
            n += 1
        self.assertGreater(n, 15)

    def test_a_merge_cut_off_half_way_is_kept_and_made_anew(self):
        t = self.anas(MINE)
        wd, sha = Path(t.data["workdir"]), self.main_moves(THEIRS)
        real = gitsafe.run

        class Killed(BaseException):
            pass

        def half(args, cwd, pre=(), **kw):
            if args[0] == "merge":
                (wd / "README.md").write_text("half\n<<<<<<< HEAD\n")
                (wd / "b.txt").write_text("b\n")
                raise Killed()
            return real(args, cwd, pre, **kw)
        with mock.patch.object(gitsafe, "run", side_effect=half), self.assertRaises(Killed):
            self.join(t)
        out = self.join(t)
        ref = f"refs/ccbridge/join/{t.id}"
        self.assertIn(ref, out)
        self.assertEqual(git("show", f"{ref}:README.md", cwd=wd), "half\n<<<<<<< HEAD\n")
        self.assertEqual(self.who(wd, ref), "Ana Example <ana@example.com>|Tester")
        self.assertEqual((worktree.merge_heads(wd), (wd / "b.txt").read_text()), ([sha], "b\n"))
        self.assertNotIn("half", (wd / "README.md").read_text())


class mergeq_batch:
    """The task's batch runs: it has left the queue."""
    def __init__(self, t):
        self.t = t

    def __enter__(self):
        def fn(st):
            self.was = dict(st)
            st.update(queue=[], running={"id": "b1", "tasks": [self.t.id], "entries": [{"task": self.t.id}], "since_ts": 9e12})
        mergeq.update("proj", fn)

    def __exit__(self, *_a):
        mergeq.update("proj", lambda st: st.update(queue=self.was["queue"], running=None))


class Texts(JoinBase):
    def test_the_worker_hears_of_the_box_only_in_one(self):
        self.assertIn("ccbridge commits, merges main in", contract.beacon_prompt("t", "s", boxed=True))
        self.assertNotIn("runs in a box", contract.beacon_prompt("t", "s"))
        self.assertIn("boxed=box.on(cfg)", Path(orch_tasks.__file__).read_text())

    def test_back_by_rule_joins_main_only_with_the_box(self):
        t = self.task("a", MINE)
        sha = self.main_moves(THEIRS)
        self.assertEqual(joinmerge.for_back(t, self.cfg), "")
        self.assertIn("git merge --no-commit", next_back._note(t, sha))
        self.write_cfg(box="on")
        self.assertNotIn("git merge", next_back._note(t, sha))
        self.assertIn("README.md (changed on both sides)", joinmerge.for_back(t, self.cfg))
        self.assertEqual(worktree.merge_heads(t.data["workdir"]), [sha])


if __name__ == "__main__":
    unittest.main()

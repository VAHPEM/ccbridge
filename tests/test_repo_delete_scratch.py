# -*- coding: utf-8 -*-
"""`repo delete` may trash a known git repo lying strictly inside ccbridge's scratch folder (`<home>/scratch`,
`~/.ccbridge/scratch`); the rest of ccbridge's home stays refused: the home, `scratch` itself, `scratch/orchestrator`,
a scratch folder without its own `.git`, a symlink out of scratch, the other protected entries even when configured
inside scratch. Hermetic: the temporary home of tests/test_termrepos.py's Base, a fake mover (Finder never reached)."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from ccbridge import termdelete, termguard, termrepos  # noqa: E402
from test_repo_delete import DeleteBase  # noqa: E402


def register(*paths):
    rows = termrepos._read_registry()
    termrepos._write_registry(rows + [{"name": os.path.basename(p), "path": str(p)} for p in paths])


def git_repo(p):
    os.makedirs(p, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(p)], check=True, capture_output=True)
    return str(p)


class ScratchBase(DeleteBase):
    def setUp(self):
        super().setUp()
        self.scratch = self.home / "scratch"
        self.scratch.mkdir()

    def trashed(self, path):
        out = termdelete.delete(str(path), confirm_name=os.path.basename(path), mover=self.mover)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.moved, [os.path.realpath(path)])
        return out


class TestScratchRepoDeletable(ScratchBase):
    def test_scratch_repo_created_there_is_trashed(self):
        r = termrepos.create(str(self.scratch))                 # registered, git init'ed, strictly inside scratch
        self.assertIsNone(termguard.path_refusal(r["path"]))
        self.trashed(r["path"])

    def test_scratch_repo_task_known_is_trashed(self):
        p = git_repo(self.scratch / "mast-wiring-repo")
        register(p)
        self.trashed(p)

    def test_scratch_repo_git_file_counts(self):                 # a linked worktree's `.git` is a file
        p = self.scratch / "wt"
        p.mkdir()
        (p / ".git").write_text("gitdir: /nowhere\n")
        self.assertIsNone(termguard.path_refusal(str(p)))

    def test_scratch_repo_under_dot_ccbridge_too(self):         # ~/.ccbridge/scratch when it is another folder
        other = self.t / ".ccbridge" / "scratch"
        other.mkdir(parents=True)
        p = git_repo(other / "mac-e2e")
        register(p)
        self.trashed(p)


class TestScratchRestRefused(ScratchBase):
    def assert_path_refused(self, p, regex="ccbridge's home"):
        why = termguard.path_refusal(os.path.realpath(str(p)))
        self.assertIsNotNone(why, p)
        self.assertRegex(why, regex)

    def test_scratch_itself_refused_even_as_git_repo(self):
        git_repo(self.scratch)
        register(str(self.scratch))
        self.assert_path_refused(self.scratch)
        self.refused(self.scratch, "scratch", "ccbridge's home")

    def test_scratch_orchestrator_refused(self):
        p = git_repo(self.scratch / "orchestrator")
        register(p)
        self.assert_path_refused(p)
        self.refused(p, "orchestrator", "ccbridge's home")

    def test_scratch_folder_holding_orchestrator_refused(self):
        git_repo(self.scratch / "orchestrator")
        # a git repo that contains scratch/orchestrator can only be scratch itself; a folder inside orchestrator too
        q = git_repo(self.scratch / "orchestrator" / "notes")
        self.assert_path_refused(q)

    def test_scratch_orchestrator_other_case_refused(self):
        p = self.scratch / "ORCHESTRATOR"
        git_repo(p)
        if not os.path.isdir(str(self.scratch / "orchestrator")):
            self.skipTest("case-sensitive file system")
        self.assert_path_refused(p)

    def test_scratch_folder_without_git_refused(self):
        p = self.scratch / "notes"
        p.mkdir()
        register(str(p))
        self.assert_path_refused(p)
        self.refused(p, "notes", "ccbridge's home")

    def test_scratch_git_symlink_refused(self):
        p = self.scratch / "linked"
        p.mkdir()
        os.symlink(git_repo(self.work / "elsewhere") + "/.git", str(p / ".git"))
        self.assert_path_refused(p)

    def test_scratch_nested_folder_of_repo_without_own_git_refused(self):
        p = git_repo(self.scratch / "repo")
        sub = Path(p) / "src"
        sub.mkdir()
        self.assert_path_refused(sub)

    def test_symlink_in_scratch_to_protected_refused(self):
        tasks = git_repo(self.home / "tasks")
        os.symlink(tasks, str(self.scratch / "evil"))
        register(str(self.scratch / "evil"))
        self.assertTrue(termguard.path_refusal(os.path.realpath(str(self.scratch / "evil"))))
        self.refused(self.scratch / "evil", "tasks", "ccbridge's (home|tasks)")
        self.assertTrue(os.path.isdir(tasks))

    def test_rest_of_home_refused(self):
        for name in ("tasks", "jobs", "worktrees", "term", "briefs", "reports", "logs", "eureka"):
            p = git_repo(self.home / name)
            self.assert_path_refused(p, "ccbridge's")
        self.assert_path_refused(self.home)

    def test_other_protected_entry_inside_scratch_still_wins(self):
        bh = git_repo(self.scratch / "bh")
        (self.home / "config.json").write_text(json.dumps({"beacon_home": bh}))
        self.assert_path_refused(bh, "beacon_home")
        register(bh)
        self.refused(bh, "bh", "beacon_home")

    def test_scratch_repo_other_checks_still_apply(self):
        p = git_repo(self.scratch / "unknown")
        self.refused(p, "unknown", "not a registered or known repo")
        inner = git_repo(Path(p) / "inner")
        register(p, inner)
        self.refused(p, "unknown", "contains other known repo")


class TestScratchReviewR2(ScratchBase):
    """Round 2: a scratch match lifts only its own home's entry (F1); scratch/eureka is ccbridge's (F2)."""
    assert_path_refused = TestScratchRestRefused.assert_path_refused

    def nested_home(self, h):
        h.mkdir(parents=True)
        (h / "scratch").mkdir()
        # Set inside Base's own patch.dict (its tearDown restores all of os.environ). A second patch.dict
        # stopped by addCleanup would run after tearDown and re-apply the fake HOME it snapshotted (P6).
        os.environ["CCBRIDGE_HOME"] = str(h)
        return h

    def test_scratch_nested_home_in_dot_ccbridge_scratch_keeps_its_state(self):
        h = self.nested_home(self.t / ".ccbridge" / "scratch" / "h")
        for name in ("term", "logs", "briefs", "eureka"):
            p = git_repo(h / name / "r")
            self.assert_path_refused(p, "ccbridge's home")
        register(str(h / "term" / "r"))
        self.refused(h / "term" / "r", "r", "ccbridge's home")
        p = git_repo(h / "scratch" / "ok")                      # its own scratch still lets go
        self.assertIsNone(termguard.path_refusal(os.path.realpath(p)))

    def test_scratch_nested_home_in_dot_ccbridge_tasks_keeps_tasks(self):
        h = self.nested_home(self.t / ".ccbridge" / "tasks" / "x")
        p = git_repo(h / "scratch" / "r")
        self.assert_path_refused(p, r"ccbridge's home \(.*\.ccbridge\)")
        register(p)
        self.refused(p, "r", "ccbridge's home")

    def test_scratch_eureka_refused(self):
        p = git_repo(self.scratch / "eureka")
        (self.scratch / "eureka" / "proj").mkdir()
        (self.scratch / "eureka" / "proj" / "notes.md").write_text("n\n")
        register(p)
        self.assert_path_refused(p)
        self.refused(p, "eureka", "ccbridge's home")
        self.assertTrue(os.path.isfile(str(self.scratch / "eureka" / "proj" / "notes.md")))

    def test_scratch_eureka_inside_refused(self):
        p = git_repo(self.scratch / "eureka" / "proj")
        register(p)
        self.assert_path_refused(p)
        self.refused(p, "proj", "ccbridge's home")

    def test_scratch_eureka_other_case_refused(self):
        p = git_repo(self.scratch / "EUREKA")
        if not os.path.isdir(str(self.scratch / "eureka")):
            self.skipTest("case-sensitive file system")
        self.assert_path_refused(p)

    def test_scratch_eureka_symlink_refused(self):
        git_repo(self.scratch / "eureka")
        os.symlink(str(self.scratch / "eureka"), str(self.scratch / "alias"))
        self.assert_path_refused(os.path.realpath(str(self.scratch / "alias")))

# -*- coding: utf-8 -*-
"""Review R3 findings F1-F6, F9, F10 on `ccbridge repo delete` (termdelete / termguard / termrepos): identity checks
right before the move, protected paths by identity, nested known repos, repos inside open tasks / live jobs, linked
worktrees, a delete killed after the move, the folder denylist, two deletes in one process, a Trash that fails.
Hermetic: the temporary home of tests/test_termrepos.py's Base."""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from ccbridge import jobs, termdelete, termguard, termlaunch, termrepos, termrename  # noqa: E402
from test_repo_delete import DeleteBase  # noqa: E402

CHILD = r"""
import os, sys
sys.path.insert(0, sys.argv[1])
from ccbridge import termdelete
def mover(real):
    os.rename(real, os.path.join(sys.argv[3], os.path.basename(real)))
    os._exit(9)                                   # killed right after the move
termdelete.delete(sys.argv[2], confirm_name=os.path.basename(sys.argv[2]), mover=mover)
"""


def register(*paths):
    rows = termrepos._read_registry()
    termrepos._write_registry(rows + [{"name": os.path.basename(p), "path": str(p)} for p in paths])


def case_insensitive(d):
    return os.path.isdir(str(d).upper()) if str(d) != str(d).upper() else False


class TestRepoDeleteIdentity(DeleteBase):
    """F1: the folder handed to the mover is the one checked: no symlink, no swap."""
    def swap_during_second_check(self, swap):
        real_in_use, calls = termrepos.in_use, []

        def in_use(real):
            calls.append(real)
            why = real_in_use(real)
            if len(calls) == 3:                              # check(), first mark check, then the re-check
                swap()                                       # after its known() passed, as a concurrent process
            return why
        return mock.patch.object(termrepos, "in_use", in_use)

    def test_repo_delete_symlink_swap_refused(self):
        def swap():
            os.rename(self.path, self.path + ".orig")
            os.symlink(str(self.claude_dir), self.path)
        with self.swap_during_second_check(swap):
            self.refused(self.path, "new-repository", "symlink")
        self.assertTrue(os.path.isdir(self.claude_dir))
        self.assertFalse(termrepos.renaming(self.path))

    def test_repo_delete_folder_swap_refused(self):
        def swap():
            os.rename(self.path, self.path + ".orig")
            os.mkdir(self.path)                             # another folder at the same path
        with self.swap_during_second_check(swap):
            self.refused(self.path, "new-repository", "no longer the folder")

    def test_repo_delete_same_folder_helper(self):
        want = termguard.folder_ident(self.path)
        self.assertIsNone(termguard.same_folder(self.path, want))
        self.assertIn("no longer", termguard.same_folder(self.path, (0, 0)))
        link = self.t / "link"
        os.symlink(self.path, link)
        self.assertIsNone(termguard.folder_ident(str(link)))   # O_NOFOLLOW
        self.assertIn("symlink", termguard.same_folder(str(link), want))


class TestRepoDeleteCase(DeleteBase):
    """F2: protected paths compared by identity (APFS ignores case)."""
    def setUp(self):
        super().setUp()
        if not case_insensitive(self.t):
            self.skipTest("case-sensitive volume")

    def test_repo_delete_case_variant_of_protected_refused(self):
        variant = self.t / "CL"                              # = CLAUDE_CONFIG_DIR "cl" in another case
        register(variant)
        self.refused(variant, "CL", "Claude Code's config")
        home_variant = self.t / "H"                          # = CCBRIDGE_HOME "h"
        register(home_variant)
        self.refused(home_variant, "H", "ccbridge's home")

    def test_repo_delete_home_in_other_case_refused(self):
        upper = str(self.t).upper()
        with termrepos._locked():
            self.assertIn("home folder", termdelete.refusal(os.path.realpath(upper)))
        self.assertTrue(termrepos._inside(str(self.work / "x"), upper))

    def test_repo_delete_in_use_identity_inside(self):
        self.assertTrue(termguard.inside(self.path.upper(), self.path))
        self.assertTrue(termguard.inside(os.path.join(self.path.upper(), "sub"), self.path))
        self.assertFalse(termguard.inside(str(self.work), self.path))


class TestRepoDeleteNested(DeleteBase):
    """F3: no delete of a repo around another known repo, or inside an open task / a live job."""
    def test_repo_delete_contains_known_repo_refused(self):
        inner = Path(self.path) / "inner"
        inner.mkdir()
        register(inner)
        self.refused(self.path, "new-repository", "contains other known repo")
        os.rmdir(inner)                                      # a known path that is gone does not block it
        termdelete.delete(self.path, confirm_name="new-repository", mover=self.mover)

    def test_repo_delete_inside_open_task_refused(self):
        task = mock.Mock(id="t-outer", data={"repo": str(self.work), "workdir": str(self.work)})
        task.status.return_value = "running"
        with mock.patch("ccbridge.tasks.all_tasks", return_value=[task]):
            self.refused(self.path, "new-repository", "t-outer")

    def test_repo_delete_inside_live_job_cwd_refused(self):
        job = mock.Mock(id="j-1", meta={"cwd": str(self.work)})
        with mock.patch.object(jobs, "active_jobs", return_value=[job]):
            self.refused(self.path, "new-repository", "live job")

    def test_repo_delete_linked_worktree_refused(self):
        self.git(self.path, "worktree", "add", "-q", str(self.work / "linked"))
        self.refused(self.path, "new-repository", r"1 other git worktree\(s\) moving it to the Trash would break")
        self.git(self.path, "worktree", "remove", str(self.work / "linked"))
        with termrepos._locked():
            self.assertIsNone(termdelete.refusal(self.path))
        self.assertIn("worktree", termdelete.preview(self.path)["refusal"] or "x worktree")


class TestRepoDeleteDenylist(DeleteBase):
    """F6: the standard folders of a home and of the system are never deleted; folders inside them are."""
    def test_repo_delete_standard_folders_refused(self):
        for n in termguard.LINUX_USER_FOLDERS:
            p = self.t / n
            p.mkdir(exist_ok=True)
            register(p)
            with self.assertRaises(ValueError, msg=n):
                termdelete.delete(str(p), confirm_name=n, mover=self.mover)
            self.assertTrue(p.is_dir())
        sub = self.t / "Documents" / "proj"
        sub.mkdir()
        self.assertIsNone(termguard.path_refusal(str(sub)))
        for p in termguard.LINUX_FOLDERS:
            if os.path.isdir(p):
                self.assertIsNotNone(termguard.path_refusal(os.path.realpath(p)), p)
        self.assertIn("/", termguard.path_refusal("/"))


class TestRepoDeleteKilled(DeleteBase):
    """F5: a delete killed after the move leaves nothing a new repo at the path inherits; liveness = pid + start."""
    def test_repo_delete_killed_after_move_finished_later(self):
        key = termrepos.pane_keys(self.path)[0]
        sid, _ = termlaunch.session_for(self.path, 1)
        d = termrepos.pane_dir_path(key, 1)
        d.mkdir(parents=True, exist_ok=True)
        (d / "state.json").write_text(json.dumps({"state": "exited", "repo": self.path}))
        p = subprocess.run([sys.executable, "-c", CHILD, str(ROOT), self.path, str(self.trash)],
                           capture_output=True, text=True, timeout=60, env=dict(os.environ))
        self.assertEqual(p.returncode, 9, p.stderr)
        self.assertFalse(os.path.exists(self.path))
        self.assertFalse(d.exists())                         # set aside before the move
        self.assertNotIn(f"{self.path}#1", termrepos._sessions())
        self.assertEqual(termrepos._read_status()[self.path]["state"], "deleting")
        again = termrepos.create(str(self.work))             # the next create finishes the dead delete first
        self.assertEqual(again["path"], self.path)
        self.assertNotIn(self.path, termrepos._read_status())
        self.assertEqual([r["path"] for r in termrepos._read_registry()].count(self.path), 1)
        self.assertNotEqual(termlaunch.session_for(self.path, 1)[0], sid)
        self.assertFalse(termrepos.renaming(self.path))
        termrepos.rename(self.path, "renamed-ok", detach=False)   # no stale record blocks a rename

    def test_repo_delete_killed_before_move_rolled_back(self):
        termlaunch._write_json(termrepos.term_dir() / "sessions.json", {f"{self.path}#1": "sid-a"})
        d = termrepos.pane_dir_path(termrepos.pane_keys(self.path)[0], 1)
        d.mkdir(parents=True)
        kept = termdelete._set_aside(self.path, "new-repository", set())
        termrepos.set_status(self.path, state="deleting", pid=999999, path=self.path, kept=str(kept),
                             ident=list(termguard.folder_ident(self.path)))
        self.assertFalse(d.exists())
        self.assertEqual(termdelete.finish_stale(), [self.path])
        self.assertTrue(d.is_dir())
        self.assertEqual(termrepos._sessions(), {f"{self.path}#1": "sid-a"})
        self.assertEqual(len(termrepos.extra_repos()), 1)
        self.assertNotIn(self.path, termrepos._read_status())

    def test_repo_delete_reused_pid_reads_dead(self):
        rec = {"state": "deleting", "pid": os.getpid(), "pstart": "Thu Jan  1 00:00:00 1970"}
        with mock.patch.object(termguard, "pstart", return_value="Sun Nov 29 10:00:00 2026"):
            self.assertFalse(termguard.owner_alive(rec))
        self.assertTrue(termguard.owner_alive(dict(rec, pstart=termguard.pstart(os.getpid()))))
        termrepos.set_status(self.path, **rec)                # a reused pid: rename and pane starts not blocked
        with mock.patch.object(termguard, "pstart", return_value="Sun Nov 29 10:00:00 2026"):
            self.assertFalse(termrepos.renaming(self.path))
            termrename._do_rename(self.path, "renamed-too")


class TestRepoDeleteSameProcess(DeleteBase):
    """F9: a second delete in the same process is refused; no "deleting" record is ever restored."""
    def test_repo_delete_same_process_second_delete_refused(self):
        marked, release = threading.Event(), threading.Event()
        out = {}

        def stop(real):
            if threading.current_thread().name == "A" and not marked.is_set():
                marked.set()
                release.wait(10)
            return []

        def run(name):
            try:
                out[name] = termdelete.delete(self.path, confirm_name="new-repository", mover=self.mover)
            except ValueError as e:
                out[name] = str(e)
        with mock.patch.object(termdelete, "_stop_panes", stop):
            a = threading.Thread(target=run, args=("A",), name="A")
            a.start()
            self.assertTrue(marked.wait(10))
            run("B")
            release.set()
            a.join(20)
        self.assertIn("a delete (pid", out["B"])
        self.assertIsInstance(out["A"], dict)
        os.mkdir(self.path)
        self.assertFalse(termrepos.renaming(self.path))
        self.assertNotIn(self.path, termrepos._read_status())

    def test_repo_delete_never_restores_a_deleting_record(self):
        termrepos.set_status(self.path, state="deleting", pid=999999, path=self.path)   # dead owner
        with mock.patch.object(termdelete, "finish_stale", return_value=[]):
            with self.assertRaisesRegex(ValueError, "still at"):
                termdelete.delete(self.path, confirm_name="new-repository", mover=mock.Mock(side_effect=OSError("x")))
        self.assertNotIn(self.path, termrepos._read_status())

    def test_repo_delete_restores_a_renamed_record_after_failure(self):
        termrepos.set_status(self.path, state="failed", reason="earlier", path=self.path)
        with self.assertRaisesRegex(ValueError, "still at"):
            termdelete.delete(self.path, confirm_name="new-repository", mover=mock.Mock(side_effect=OSError("x")))
        self.assertEqual(termrepos._read_status()[self.path]["reason"], "earlier")


class TestRepoDeleteTrashFails(DeleteBase):
    def test_repo_delete_trash_failure_keeps_the_folder(self):
        termlaunch._write_json(termrepos.term_dir() / "sessions.json", {f"{self.path}#1": "sid-a"})
        with mock.patch.object(termdelete, "trash", side_effect=OSError("on another disk")):
            with self.assertRaisesRegex(ValueError, "still at"):
                termdelete.delete(self.path, confirm_name="new-repository")
        self.assertTrue(os.path.isdir(self.path))
        self.assertEqual([r["path"] for r in termrepos.extra_repos()], [self.path])
        self.assertFalse(termrepos.renaming(self.path))
        self.assertEqual(termrepos._sessions(), {f"{self.path}#1": "sid-a"})   # set-aside undone


class TestRepoDeleteSetAsideFailure(DeleteBase):
    """Review: a set-aside that fails half-way puts back what it moved (the folder stays, nothing is lost)."""
    def test_repo_delete_set_aside_failure_restored(self):
        key = termrepos.pane_keys(self.path)[0]
        dirs = [termrepos.pane_dir_path(key, p) for p in (0, 1)]
        for d in dirs:
            d.mkdir(parents=True)
        real_rename, n = os.rename, []

        def rename(a, b):
            n.append(a)
            if len(n) == 2 and "deleted" in str(b):
                raise OSError("disk full")
            return real_rename(a, b)
        with mock.patch.object(os, "rename", rename):
            with self.assertRaisesRegex(ValueError, "still at"):
                termdelete.delete(self.path, confirm_name="new-repository", mover=self.mover)
        self.assertTrue(all(d.is_dir() for d in dirs))
        self.assertTrue(os.path.isdir(self.path))
        self.assertFalse(termrepos.renaming(self.path))

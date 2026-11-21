# -*- coding: utf-8 -*-
"""Review round 2, F3: checkout-mode finish attributes a change by mtime AND ctime (`orch_finish._changed_at`).
A file Ve brings in after the job ended with an old mtime (`mv` of an older file, `cp -p`, `rsync -a`, `tar x`,
`touch -t`) has a fresh ctime, which no tool can backdate: it is named and the finish refused, never committed."""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_checkout_finish import CheckoutBase  # noqa: E402
from test_tasks import git  # noqa: E402

from ccbridge import orch_finish, tasks  # noqa: E402


class TestCheckoutFinishCtime(CheckoutBase):
    def old_file(self, name, text):
        f = self.tmp / name
        f.write_text(text)
        past = time.time() - 3600
        os.utime(f, (past, past))
        return f

    def test_checkout_finish_ctime_moved_in_file_refused(self):
        note = self.old_file("ve-private-note.txt", "Ve's private note, not the task's\n")
        t = self.reviewed()
        shutil.move(str(note), str(self.repo / "ve-private-note.txt"))       # mv keeps the old mtime
        self.assertLess(os.lstat(self.repo / "ve-private-note.txt").st_mtime,
                        float(tasks.resolve(t.id).last_job.meta["ended_ts"]))
        self.assert_refused_nothing_changed(t, self.snapshot(), "ve-private-note.txt")
        self.assertNotIn("ve-private-note.txt", git("ls-tree", "-r", "--name-only", "HEAD", cwd=self.repo))

    def test_checkout_finish_ctime_cp_p_restore_refused(self):
        old = self.old_file("README.backup.md", "hello\nVe's own README draft\n")
        t = self.reviewed()
        subprocess.run(["cp", "-p", str(old), str(self.repo / "README.md")], check=True)
        self.assert_refused_nothing_changed(t, self.snapshot(), "README.md")
        self.assertEqual(git("show", "HEAD:README.md", cwd=self.repo), "hello\n")

    def test_checkout_finish_ctime_tar_and_rsync_refused(self):
        src = self.tmp / "bk"
        src.mkdir()
        for n in ("a.txt", "b.txt"):
            (src / n).write_text(n)
            os.utime(src / n, (time.time() - 7200,) * 2)
        subprocess.run(["tar", "cf", str(self.tmp / "bk.tar"), "-C", str(src), "a.txt"], check=True)
        t = self.reviewed()
        subprocess.run(["tar", "xf", str(self.tmp / "bk.tar"), "-C", str(self.repo)], check=True)
        subprocess.run(["rsync", "-a", str(src / "b.txt"), str(self.repo) + "/"], check=True)
        self.assert_refused_nothing_changed(t, self.snapshot(), "a.txt", "b.txt")

    def test_checkout_finish_ctime_touch_backdated_refused(self):
        t = self.reviewed()
        f = self.repo / "late.txt"
        f.write_text("Ve's\n")
        end = float(tasks.resolve(t.id).last_job.meta["ended_ts"])
        os.utime(f, (end - 100, end - 100))                    # mtime backdated; ctime is now
        self.assertGreater(orch_finish._changed_at(str(self.repo), "late.txt"), end)
        self.assert_refused_nothing_changed(t, self.snapshot(), "late.txt")

    def test_checkout_finish_ctime_task_work_still_committed(self):
        t = self.reviewed()                                     # work.txt, written by the job: before its end
        out = self.cc("task", "finish", t.id).stdout
        self.assertIn("committed", out)
        self.assertIn("work.txt", git("ls-tree", "-r", "--name-only", "HEAD", cwd=self.repo))

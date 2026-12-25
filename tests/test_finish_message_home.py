# -*- coding: utf-8 -*-
"""No message of a finish names the home folder (`orch_trailers.tilde`): finish commit, merge commit, trailers,
`--message`, both ways of `--no-commit`. HOME is a temporary folder with an unusual name."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import TaskBase, git  # noqa: E402

from ccbridge import cli_base, config, orch_finish, orch_trailers, orchestrator, tasks  # noqa: E402
from ccbridge.orch_trailers import tilde  # noqa: E402


class TestTilde(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {"HOME": "/srv/u ser+1"})
        p.start()
        self.addCleanup(p.stop)

    def test_finish_message_home_paths(self):
        h = "/srv/u ser+1"
        for given, want in (
                (f"done ({h}/.ccbridge/worktrees/x)", "done (~/.ccbridge/worktrees/x)"),
                (f"in {h}.", "in ~."),
                (f"{h}", "~"),
                (f"a={h}/a:{h}/b `{h}/c` **{h}/d**", "a=~/a:~/b `~/c` **~/d**"),
                (f"-I{h}/inc file://{h}/f", "-I~/inc file://~/f"),
        ):
            self.assertEqual(tilde(given), want)

    def test_finish_message_home_other_paths_stay(self):
        h = "/srv/u ser+1"
        for same in (f"{h}2/x", f"{h}-old/x", f"{h}.bak", f"/mnt{h}/x", f"/mnt/backup{h}", "~/x", "/srv/other", ""):
            self.assertEqual(tilde(same), same)

    def test_finish_message_home_symlinked(self):
        with tempfile.TemporaryDirectory() as d:
            real, link = Path(d, "real"), Path(d, "link")
            real.mkdir()
            link.symlink_to(real)
            with mock.patch.dict(os.environ, {"HOME": str(link) + "/"}):
                self.assertEqual(tilde(f"{link}/a {os.path.realpath(real)}/b"), "~/a ~/b")

    def test_finish_message_home_cut_after_shortening(self):
        t = mock.Mock(id="t1", data={"title": "x" * 68 + " /srv/u ser+1/y", "beacon_run": "/srv/u ser+1/runs/t1"})
        s = {"problems": [{"id": "P1", "title": "y" * 85 + " /srv/u ser+1/z", "status": "done",
                           "candidate": "z" * 154 + " /srv/u ser+1/w"}]}
        msg = orch_trailers._default_message(t, s, [])
        self.assertNotIn("/srv", msg)
        self.assertIn("beacon run ~/runs/t1.", msg)

    def test_finish_message_home_cut_title(self):
        spec = "# " + "x" * 60 + " /srv/u ser+1/notes.txt is read twice\n\nbody\n"
        title = cli_base.title_of(spec, "task")      # a cut at 70 would fall inside the home path
        self.assertEqual(title, ("x" * 60 + " ~/notes.txt is read twice")[:70])
        t = mock.Mock(id="t1", data={"title": title, "beacon_run": "t1"})
        msgs = orch_trailers._default_message(t, {"problems": []}, []) + orch_finish.merge_message(t, [])
        self.assertNotIn("/srv", msgs)

    def test_finish_message_home_task_id(self):
        tid = tasks.new_id_base("Fix /srv/u ser+1/notes")
        self.assertTrue(tid.endswith("-fix-notes"), tid)


class TestFinishNamesNoHome(TaskBase):
    def setUp(self):
        super().setUp()
        self.userhome = os.path.realpath(self.repo.parent)       # the repo, worktrees and runs lie below it
        p = mock.patch.dict(os.environ, dict(self.env, HOME=self.userhome))
        p.start()
        self.addCleanup(p.stop)
        for name in ("refuse_inside_worker", "notify", "restart_board"):     # the suite may run in a worker
            q = mock.patch.object(orch_finish, name, **({"return_value": []} if name == "restart_board" else {}))
            q.start()
            self.addCleanup(q.stop)
        self.cfg = config.load()

    def reviewed(self, *args):
        t, _ = self.new_task(None, None, *args)
        self.tick()
        self.assertEqual(t.status(), "review")
        return t

    def work(self, t):
        Path(t.data["workdir"], "work.txt").write_text("w\n")

    def messages(self, n):
        return git("log", f"-{n}", "--format=%B", cwd=self.repo)

    def test_finish_message_home_commit_and_merge(self):
        t = self.reviewed("--worktree", "yes")
        self.work(t)
        (self.repo / "other.txt").write_text("o\n")      # the base moves on: a merge commit, not a fast-forward
        git("add", "other.txt", cwd=self.repo)
        git("commit", "-qm", "other", cwd=self.repo)
        orchestrator.finish_task(t, self.cfg, trailers=[f"Suite-Output: {self.userhome}/suite.txt"],
                                 no_queue_why="test")
        msgs = self.messages(3)
        self.assertIn("Merge ccbridge task " + t.id, msgs)
        self.assertEqual(msgs.count("Suite-Output: ~/suite.txt"), 2)
        self.assertIn("beacon run ~/", msgs)
        self.assertNotIn(self.userhome, msgs)

    def test_finish_message_home_own_message(self):
        t = self.reviewed("--worktree", "yes")
        self.work(t)
        orchestrator.finish_task(t, self.cfg, message=f"Subject\n\nSee {self.userhome}/out.txt.\n\nLog: {self.userhome}/l",
                                 trailers=[f"Log: {self.userhome}/l"], no_queue_why="test")
        msg = self.messages(1)
        self.assertIn("See ~/out.txt.", msg)
        self.assertEqual(msg.count("Log: ~/l"), 1)
        self.assertNotIn(self.userhome, msg)

    def no_commit(self, work, **kw):
        t = self.reviewed("--worktree", "yes")
        if work:
            self.work(t)
        head = git("rev-parse", "HEAD", cwd=self.repo)
        out = "\n".join(orchestrator.finish_task(t, self.cfg, commit=False, **kw))
        self.assertIn("~/", out)
        self.assertNotIn(self.userhome, out)
        self.assertNotIn(self.userhome, tasks.resolve(t.id).data.get("commit") or "")
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo), head)
        return out

    def test_finish_message_home_no_commit_kept(self):
        self.assertIn("kept for Ve", self.no_commit(True))

    def test_finish_message_home_no_commit_removed(self):
        self.assertIn("removed", self.no_commit(False))

    def test_finish_message_home_no_commit_in(self):
        sha = git("rev-parse", "HEAD", cwd=self.repo).strip()
        self.assertIn("its content is in " + sha[:10], self.no_commit(True, into=sha))

    def test_finish_message_home_checkout_commit(self):
        t, _ = self.new_task(None, None, "--worktree", "no")
        self.work(t)         # before the job ends: a later change is not the task's
        self.tick()
        orchestrator.finish_task(t, self.cfg, no_queue_why="test")
        msg = self.messages(1)
        self.assertIn("ccbridge task " + t.id, msg)
        self.assertIn("beacon run ~/", msg)
        self.assertNotIn(self.userhome, msg)

    def test_finish_message_home_merge_queue(self):
        t = self.reviewed("--worktree", "yes")
        msg = orch_finish.merge_message(t, [f"Suite-Output: {self.userhome}/suite.txt"])
        self.assertIn("Suite-Output: ~/suite.txt", msg)
        self.assertNotIn(self.userhome, msg)


if __name__ == "__main__":
    unittest.main()

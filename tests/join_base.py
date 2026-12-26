# -*- coding: utf-8 -*-
"""What the tests of `task join-main` share: real repositories, a faked worker (`JoinBase`), and a task's own box (`a_box`)."""
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_queue as mq  # noqa: E402

from ccbridge import box, joinmerge, jobs, orchestrator, tasks  # noqa: E402
from ccbridge.orch_base import OrchestratorError  # noqa: E402

git = mq.git
MINE, THEIRS = {"README.md": "hello\nmine\n", "new.txt": "n\n"}, {"README.md": "hello\ntheirs\n", "b.txt": "b\n"}
BOTH = "hello\nmine\ntheirs\n"


class JoinBase(mq.MQBase):
    def setUp(self):
        super().setUp()
        self.sent, self.problems, self.added = [], None, []
        for p in (mock.patch.object(orchestrator, "continue_task", side_effect=self.goes_on),
                  mock.patch.object(orchestrator, "add_problem", side_effect=lambda *a, **k: self.added.append(a[2]) or ({}, ["added"])),
                  mock.patch.object(joinmerge, "ledger_state", side_effect=lambda *a: self.problems and {"problems": self.problems}),
                  mock.patch.object(joinmerge, "_job", side_effect=lambda t: t.data_now.get("fake_job"))):
            p.start()
            self.addCleanup(p.stop)

    def goes_on(self, t, cfg, note=None, window=True, **kw):
        self.sent.append(note)
        t.update(fake_job=f"j{len(self.sent)}")
        return mock.Mock(id="j"), ["job j started"]

    def main_moves(self, files):
        for rel, text in files.items():
            if text is None:
                (self.repo / rel).unlink()
            else:
                (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
                (self.repo / rel).write_text(text)
        git("add", "-A", "-f", cwd=self.repo)
        git("commit", "-q", "-m", "main moved", cwd=self.repo)
        return git("rev-parse", "main", cwd=self.repo).strip()

    def join(self, t, **kw):
        return "\n".join(orchestrator.join_main(tasks.resolve(t.id), self.cfg, **kw))

    def refused(self, fn, *parts):
        with self.assertRaises(OrchestratorError) as e:
            fn()
        for x in parts:
            self.assertIn(x, str(e.exception))
        return str(e.exception)

    def in_conflict(self, mine=None, theirs=None):
        t = self.task("a", mine or MINE)
        sha = self.main_moves(theirs or THEIRS)
        self.join(t)
        return tasks.resolve(t.id), Path(t.data["workdir"]), sha

    def merged(self, t):
        self.enqueue(t)
        self.assertEqual(self.run_queue(), 0)
        self.assertEqual(self.results()[t.id]["state"], "done", self.results())

    def a_box(self, t):
        d = self.home / "jobs" / "20260101-000000-x"
        d.mkdir(parents=True, exist_ok=True)
        beacon = self.tmp / "run"
        beacon.mkdir(exist_ok=True)
        return box.worker(jobs.Job(d), {"cwd": t.data["workdir"], "repo": str(self.repo), "beacon_run": str(beacon), "task": t.id}, self.cfg)

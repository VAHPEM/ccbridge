# -*- coding: utf-8 -*-
"""Race mode is gone; a race-era dossier left on disk (`races/<id>.json`, `-rN` tasks with `race` / `race_index` /
`race_lost_to` fields and the old statuses `lost` / `stopped`) reads as a plain task: `task list`, `task show`,
`board`, `doctor` and the board server's runs.json never raise. A stored `lost` stays `lost` (token audit stores
and reads it for its follow-ups); the race-only `stopped` shows as `needs_orchestrator` (a plain task whose job
ended). Synthetic data in the test's own HOME."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import TaskBase  # noqa: E402

from ccbridge import tasks, webruns  # noqa: E402

RID = "t1116-104609-race-probe-find-marker"


class TestLegacyRace(TaskBase):
    def setUp(self):
        super().setUp()
        races = self.home / "races"
        races.mkdir(parents=True, exist_ok=True)
        (races / f"{RID}.json").write_text(json.dumps({
            "id": RID, "n": 2, "title": "race probe", "siblings": [f"{RID}-r1", f"{RID}-r2"],
            "winner": f"{RID}-r1", "history": [{"event": "won", "task": f"{RID}-r1", "ts": "2026-11-16T13:27:24+0700"}]}))
        (races / f"{RID}.lock").write_text("")
        # as orch_race made them: create_task(worktree_mode="yes") -> workdir + branch; the old status stored on disk
        self.lost = tasks.new_task("race probe", task_id=f"{RID}-r2", repo=str(self.repo), mode="beacon",
                                   worktree=True, workdir=str(self.tmp / "wt" / "r2"), branch=f"ccbridge/{RID}-r2",
                                   race=RID, race_index=2, race_n=2, race_lost_to=f"{RID}-r1")
        self.lost.update(status="lost")
        self.stopped = tasks.new_task("race probe", task_id=f"{RID}-r1", repo=str(self.repo), mode="beacon",
                                      worktree=True, workdir=str(self.tmp / "wt" / "r1"), branch=f"ccbridge/{RID}-r1",
                                      race=RID, race_index=1, race_n=2)
        self.stopped.update(status="stopped")

    def no_crash(self, *argv):
        p = self.cc(*argv, check=False)
        self.assertNotIn("Traceback", p.stderr, argv)
        self.assertIn(p.returncode, (0, 1), (argv, p.stderr))
        return p

    def test_legacy_race_dossier_reads_as_a_plain_task(self):
        want = {self.lost.id: "lost", self.stopped.id: "needs_orchestrator"}  # lost: token audit's final status
        for t in (self.lost, self.stopped):
            t = tasks.resolve(t.id)
            self.assertIn(t.data["status"], ("lost", "stopped"))                   # really stored, as old data has it
            self.assertEqual(t.status(), want[t.id])
        out = self.no_crash("task", "list").stdout
        self.assertIn(self.lost.id, out)
        self.assertIn(self.stopped.id, out)
        out = self.no_crash("task", "show", self.lost.id).stdout
        self.assertIn(self.lost.id, out)
        out = self.no_crash("board").stdout
        self.assertIn(self.lost.id, out)
        self.assertNotIn("race ", out)                     # no race header, no "lost to"
        self.assertNotIn("lost to", out)
        self.no_crash("doctor")

    def test_legacy_race_dossier_board_server_runs_json(self):
        doc = webruns.runs_doc(self.home)
        runs = doc["runs"] if isinstance(doc, dict) and "runs" in doc else doc
        text = json.dumps(runs)
        self.assertIn(self.lost.id, text)
        self.assertNotIn('"race"', text)                   # no race label
        st = {r.get("id"): r.get("status") for r in runs if isinstance(r, dict)}
        for t in (self.lost, self.stopped):                # the board server agrees with Task.status
            self.assertEqual(st[t.id], tasks.resolve(t.id).status(), st)
        self.assertEqual((st[self.lost.id], st[self.stopped.id]), ("lost", "needs_orchestrator"))

    def test_legacy_race_abandon(self):
        """A race-era arm is abandoned like a plain task: rc 0, wiring step, its worktree / branch named, status
        `abandoned`; a second abandon is refused (rc 2) like any finished task's."""
        p = self.cc("task", "abandon", self.lost.id, "--why", "old race arm, cleaning up", check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"task {self.lost.id} abandoned", p.stdout)
        self.assertIn(f"on branch ccbridge/{self.lost.id}", p.stdout)
        self.assertEqual(tasks.resolve(self.lost.id).status(), "abandoned")
        p = self.cc("task", "abandon", self.lost.id, "--why", "again, by mistake", check=False)
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("a finished task cannot be abandoned", p.stderr)

    def test_legacy_race_commands_are_gone(self):
        p = self.cc("race", RID, check=False)
        self.assertEqual(p.returncode, 2)
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--race", "2", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("--race", p.stderr)
        self.assertEqual(self.cc("refresh-graphs", check=False).returncode, 2)


if __name__ == "__main__":
    unittest.main()

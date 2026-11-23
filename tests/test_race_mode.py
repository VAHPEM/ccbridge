# -*- coding: utf-8 -*-
"""Race mode (`task new --race N`): N siblings in worktrees race on one task; the first whose problems all pass wins.

test_race_mode_lifecycle_*: creation and queueing within max_parallel, the winner decided exactly once, losers stopped
and dequeued, finish abandons the losers (a worktree holding a backup is kept), abandoning the winner reopens the race,
a sibling that fails or is abandoned before anyone wins does not end it. test_race_mode_cli_*: `--race` validation and
refusals, `ccbridge race`, the board's grouping, the paragraph in each sibling's spec, the docs.

Deterministic: each sibling's fake `beacon watch` runs until the test creates go-<its task id> (FAKE_BEACON_WAIT_FILE
with {run}); per-sibling behaviour through FAKE_BEACON_PER_RUN/<task id>.json. No sleep synchronises anything."""
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import ROOT  # noqa: E402
from test_tasks import TaskBase, git  # noqa: E402

from ccbridge import orch_race, resources, tasks  # noqa: E402


class RaceBase(TaskBase):
    def setUp(self):
        super().setUp()
        self.cc("config", "max_parallel=2")
        self.per = self.tmp / "per"
        self.per.mkdir()
        self.env.update(FAKE_BEACON_WAIT_FILE=str(self.tmp / "go-{run}"), FAKE_BEACON_PER_RUN=str(self.per))

    def race(self, n=3, *more, check=True, repo=None):
        """-> (race record, CLI process)."""
        before = set(orch_race.all_ids())
        p = self.cc("task", "new", "--repo", str(repo or self.repo), "--spec", str(self.spec), "--checklist",
                    str(self.ck), "--race", str(n), "--no-window", *more, check=check)
        new = [r for r in orch_race.all_ids() if r not in before]
        return (orch_race.read(new[0]) if new else None), p

    def sibs(self, rec):
        return [tasks.Task(self.home / "tasks" / sid) for sid in rec["siblings"]]

    def release(self, t, **env):
        if env:
            (self.per / f"{t.id}.json").write_text(json.dumps(env))
        (self.tmp / f"go-{t.id}").write_text("go\n")
        self.cc("wait", t.last_job.id, "--timeout", "120", "--interval", "0.1", check=False)

    def tick(self, wait=0, extra_env=None):
        return self.cc("tick", "--wait", str(wait), "--interval", "0.2", check=False, extra_env=extra_env)

    def rec(self, rid):
        return orch_race.read(rid)


class TestRaceLifecycle(RaceBase):
    def test_race_mode_lifecycle_creation_queues_within_max_parallel(self):
        rec, p = self.race(3)
        rid = rec["id"]
        self.assertEqual(rec["siblings"], [f"{rid}-r1", f"{rid}-r2", f"{rid}-r3"])
        r1, r2, r3 = self.sibs(rec)
        self.assertEqual([r1.status(), r2.status(), r3.status()], ["running", "running", "queued"], p.stdout)
        self.assertEqual(r3.jobs, [])
        for k, t in enumerate((r1, r2, r3), 1):
            d = t.data
            self.assertTrue(d["worktree"])
            self.assertEqual(d["workdir"], str(self.tmp / "wt" / t.id))
            self.assertTrue(os.path.isdir(d["workdir"]))
            self.assertEqual(d["branch"], f"ccbridge/{t.id}")
            self.assertEqual((d["race"], d["race_index"], d["race_n"]), (rid, k, 3))
            self.assertEqual(t.read("checklist.md"), self.ck.read_text())
        self.assertIsNone(rec["winner"])
        # nothing settled yet: a tick decides nothing and the queued sibling waits for a slot
        out = self.tick().stdout
        self.assertNotIn("won", out)
        self.assertEqual(r3.status(), "queued")

    def test_race_mode_lifecycle_winner_once_losers_stopped_and_dequeued(self):
        rec, _ = self.race(3)
        rid = rec["id"]
        r1, r2, r3 = self.sibs(rec)
        r1_job = r1.last_job
        self.release(r2)
        self.assertEqual(r2.status(), "review")
        # tick --wait: the decision is new during this tick, so it returns at once (r1 still runs)
        p = self.tick(wait=60)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn(f"race {rid}: {r2.id} won", p.stdout)
        self.assertIn(f"stopped {r1.id} (job {r1_job.id}", p.stdout)
        self.assertIn(f"{r3.id}: removed from the queue: lost the race to {r2.id}", p.stdout)
        self.assertIn(f"{r2.id}: won the race {rid}", p.stdout)
        self.assertEqual(self.rec(rid)["winner"], r2.id)
        self.assertEqual(r1_job.status(), "stopped")
        self.assertEqual((r1.status(), r3.status()), ("lost", "lost"))
        self.assertEqual(r1.data["race_lost_to"], r2.id)
        self.assertEqual(r3.jobs, [])                     # it never started, and never will on its own
        self.assertNotIn(r3.id, [t.id for t in resources.queued_oldest_first()])
        # exactly once: more ticks and boards decide nothing again, start nothing, stop nothing
        for _ in range(2):
            out = self.tick().stdout + self.cc("board").stdout
            self.assertNotIn(" won (", out)
            self.assertNotIn(f"stopped {r1.id} (", out)
        self.assertEqual(r3.jobs, [])
        self.assertEqual(len(r1.jobs), 1)
        self.assertEqual([h["event"] for h in self.rec(rid)["history"]], ["won"])
        self.assertEqual(r1.read("decisions.md").count(f"lost the race {rid}"), 1)
        self.assertEqual(orch_race.declare({}, rid, r1.id, "again"), [])     # the lock + record refuse a second one
        self.assertEqual(self.rec(rid)["winner"], r2.id)
        # losers keep their worktrees until the winner is finished
        self.assertTrue(os.path.isdir(r1.data["workdir"]))
        p = self.cc("task", "continue", r1.id, check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn(f"lost the race to {r2.id}", p.stderr)
        p = self.cc("task", "finish", r3.id, check=False)
        self.assertEqual(p.returncode, 2)

    def test_race_mode_lifecycle_finish_abandons_losers_keeps_backup_worktree(self):
        rec, _ = self.race(3)
        r1, r2, r3 = self.sibs(rec)
        self.release(r2)
        self.tick()
        # a backup in a loser's worktree may hold the only copy: that worktree is kept and named
        bak = Path(r3.data["workdir"]) / "notes.md.beacon-bak"
        bak.write_text("only copy\n")
        r1_wt, r3_wt = r1.data["workdir"], r3.data["workdir"]
        out = self.cc("task", "finish", r2.id).stdout
        self.assertEqual(r2.status(), "done")
        self.assertIn("done by the worker", git("show", "main:work.txt", cwd=self.repo))
        self.assertEqual((r1.status(), r3.status()), ("abandoned", "abandoned"))
        self.assertEqual(r1.data["abandoned_why"], f"lost the race to {r2.id}")
        self.assertFalse(os.path.exists(r1_wt))
        self.assertNotIn(f"ccbridge/{r1.id}", git("branch", "--list", cwd=self.repo))
        self.assertTrue(bak.exists())
        self.assertIn(f"{r3.id}: worktree {r3_wt} and branch ccbridge/{r3.id} kept", out)
        self.assertIn("notes.md.beacon-bak", out)
        self.assertEqual([h["event"] for h in self.rec(rec["id"])["history"]], ["won", "finished"])

    def test_race_mode_lifecycle_refused_finish_abandons_nobody(self):
        rec, _ = self.race(2)
        r1, r2 = self.sibs(rec)
        self.release(r1)
        self.tick()
        (self.repo / "README.md").write_text("Ve's edit\n")      # a dirty checkout refuses the merge
        p = self.cc("task", "finish", r1.id, check=False)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(r2.status(), "lost")                  # losers are abandoned only when the winner is finished
        self.assertTrue(os.path.isdir(r2.data["workdir"]))

    def test_race_mode_lifecycle_abandoning_the_winner_reopens_the_race(self):
        rec, _ = self.race(3)
        rid = rec["id"]
        r1, r2, r3 = self.sibs(rec)
        self.release(r2)
        self.tick()
        out = self.cc("task", "abandon", r2.id, "--why", "the orchestrator rejected its work").stdout
        self.assertIn(f"race {rid} reopened", out)
        self.assertIsNone(self.rec(rid)["winner"])
        self.assertEqual(r1.status(), "needs_orchestrator")    # an ordinary stopped task again
        self.assertEqual(r3.status(), "stopped")               # it never started
        self.assertIsNone(r1.data.get("race_lost_to"))
        # nothing restarts on its own
        out = self.tick().stdout
        self.assertEqual((len(r1.jobs), r3.jobs), (1, []))
        self.assertIn(f"`ccbridge task continue {r3.id}` starts it", out)
        self.assertNotIn(" won (", out)
        # `task continue LOSER` resumes one; it can win the reopened race
        self.cc("task", "continue", r1.id, "--no-window")
        self.assertEqual(len(r1.jobs), 2)
        self.release(r1)
        out = self.tick().stdout
        self.assertIn(f"race {rid}: {r1.id} won", out)
        self.assertIn(f"{r3.id}: not running: lost the race to {r1.id}", out)
        self.assertEqual([h["event"] for h in self.rec(rid)["history"]], ["won", "reopened", "won"])

    def test_race_mode_lifecycle_failed_or_abandoned_sibling_does_not_end_the_race(self):
        rec, _ = self.race(3)
        rid = rec["id"]
        r1, r2, r3 = self.sibs(rec)
        self.release(r1, FAKE_BEACON_CRASH="1")
        self.assertEqual(r1.last_job.status(), "failed")
        out = self.tick().stdout                               # r1's slot goes to the queued r3
        self.assertIn(f"started queued task {r3.id}", out)
        self.assertIsNone(self.rec(rid)["winner"])
        self.cc("task", "abandon", r3.id, "--why", "the orchestrator stops this worker")   # not the winner: no reopen
        self.assertEqual(r3.status(), "abandoned")
        self.assertIsNone(self.rec(rid)["winner"])
        self.assertEqual(r2.status(), "running")
        self.release(r2)
        out = self.tick().stdout
        self.assertIn(f"race {rid}: {r2.id} won", out)
        self.assertEqual(r1.status(), "lost")                  # the failed one lost too; the abandoned one stays so
        self.assertEqual(r3.status(), "abandoned")

    def test_race_mode_lifecycle_pending_candidate_wins_once_accepted(self):
        env = {"FAKE_BEACON_SCENARIO": "pending"}
        before = set(orch_race.all_ids())
        self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                "--race", "2", "--no-window", extra_env=env)
        rec = orch_race.read([r for r in orch_race.all_ids() if r not in before][0])
        r1, r2 = self.sibs(rec)
        self.release(r1)
        self.assertEqual(self.ledger(r1)["problems"][0]["status"], "pending_verification")
        self.tick(extra_env=env)
        self.assertIsNone(self.rec(rec["id"])["winner"])       # a candidate waiting for the orchestrator: not yet
        self.cc("verify", r1.id, "P1", "--accept", "--why", "checked it")
        out = self.tick(extra_env=env).stdout
        self.assertIn(f"race {rec['id']}: {r1.id} won", out)
        self.assertEqual(r2.status(), "lost")


class TestRaceCli(RaceBase):
    def test_race_mode_cli_refusals(self):
        for more, msg in ((("--race", "1"), "2 to 5"), (("--race", "6"), "2 to 5"),
                          (("--race", "3", "--worktree", "no"), "--worktree no is refused"),
                          (("--race", "2", "--hold", "kali"), "--race with --hold is refused")):
            p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist",
                        str(self.ck), "--no-window", *more, check=False)
            self.assertEqual(p.returncode, 2, (more, p.stderr))
            self.assertIn(msg, p.stderr)
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--race", "two", check=False)
        self.assertEqual(p.returncode, 2)
        plain = self.tmp / "plain"
        plain.mkdir()
        p = self.cc("task", "new", "--repo", str(plain), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--race", "2", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("git repository", p.stderr)
        p = self.cc("plan", "new", "--title", "x", "--checklist", str(self.ck), "--race", "2", check=False)
        self.assertEqual(p.returncode, 2)                      # plans have no race
        self.assertEqual(tasks.all_tasks(), [])
        self.assertEqual(orch_race.all_ids(), [])
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--race", "2", check=False, extra_env={"CLAUDECODE": "1"})
        self.assertEqual(p.returncode, 2)
        self.assertIn("refused", p.stderr)
        self.assertEqual(tasks.all_tasks(), [])

    def test_race_mode_cli_spec_paragraph(self):
        rec, _ = self.race(2)
        for k, t in enumerate(self.sibs(rec), 1):
            spec = t.read("spec.md")
            self.assertTrue(spec.startswith(self.spec.read_text().rstrip("\n")))
            self.assertEqual(spec.count("# Race"), 1)
            self.assertIn(f"You are worker {k} of 2 racing on this same task (race {rec['id']})", spec)
            self.assertIn("separate worktree", spec)
            self.assertIn("The first worker whose problems all pass wins", spec)
            self.assertIn("do not coordinate with the other workers, and do not look for", spec)
            # and it reaches the session's appended prompt
            self.assertIn(f"You are worker {k} of 2", t.last_job.p("append_prompt.txt").read_text())

    def test_race_mode_cli_race_command_and_board_grouping(self):
        plain = self.new_plain_task()
        rec, _ = self.race(3)
        rid = rec["id"]
        r1, r2, r3 = self.sibs(rec)
        out = self.cc("race", rid).stdout
        self.assertIn(f"RACE {rid} · 3 workers", out)
        self.assertIn("no winner yet", out)
        for t in (r1, r2, r3):
            self.assertIn(t.id, out)
        self.assertIn("P1 todo", out)
        self.assertEqual(self.cc("race", r2.id).stdout.splitlines()[0], out.splitlines()[0])   # by a sibling too
        board = self.cc("board").stdout.splitlines()
        head = next(i for i, ln in enumerate(board) if ln.startswith(f"  race {rid} · 3 workers · no winner yet"))
        self.assertEqual([ln.split()[0] for ln in board[head + 1:head + 4]], [r1.id, r2.id, r3.id])
        self.assertTrue(all(ln.startswith("    ") for ln in board[head + 1:head + 4]))
        self.assertTrue(any(ln.startswith(f"  {plain.id}") for ln in board))
        self.release(r1)
        self.tick()
        out = self.cc("race", rid).stdout
        self.assertIn(f"winner {r1.id}", out)
        self.assertIn(f"lost to {r1.id}", out)
        self.assertIn(f"won {r1.id}", out)
        board = self.cc("board").stdout
        self.assertIn(f"race {rid} · 3 workers · winner {r1.id}", board)
        self.assertIn(f"lost to {r1.id}", board)
        # read-only `race` works inside a worker; writing commands are refused there
        inside = {"CLAUDECODE": "1"}
        self.assertEqual(self.cc("race", rid, extra_env=inside).returncode, 0)
        p = self.cc("task", "finish", r1.id, check=False, extra_env=inside)
        self.assertEqual(p.returncode, 2)
        self.assertIn("refused", p.stderr)
        p = self.cc("race", "nope", check=False)
        self.assertEqual(p.returncode, 2)       # an unknown id is a refusal (C8 review F4)

    def test_race_mode_cli_board_inside_worker_decides_nothing(self):
        rec, _ = self.race(2)
        r1, r2 = self.sibs(rec)
        self.release(r1)
        self.cc("board", extra_env={"CLAUDECODE": "1"})
        self.assertIsNone(self.rec(rec["id"])["winner"])
        self.assertEqual(r2.status(), "running")
        self.assertIn(f"{r1.id} won", self.cc("board").stdout)
        self.assertEqual(r2.status(), "lost")

    def test_race_mode_cli_docs(self):
        readme = (ROOT / "README.md").read_text()
        self.assertIn("--race", readme)
        self.assertIn("ccbridge race", readme)
        claude = (ROOT / "CLAUDE.md").read_text()
        self.assertIn("orch_race.py", claude)
        self.assertIn("--race", claude)
        self.assertIn("SUBAGENT_RULES", claude)
        # per-file internals (test names) live in docs/ARCHITECTURE.md, which CLAUDE.md names
        arch = (ROOT / "docs" / "ARCHITECTURE.md").read_text()
        self.assertIn("docs/ARCHITECTURE.md", claude)
        self.assertIn("orch_race.py", arch)
        self.assertIn("test_contract_subagents.py", arch)
        self.assertIn("SUBAGENT_RULES", arch)

    def new_plain_task(self):
        other = self.tmp / "other"
        other.mkdir()
        before = {t.id for t in tasks.all_tasks()}
        self.cc("task", "new", "--repo", str(other), "--spec", str(self.spec), "--checklist", str(self.ck),
                "--no-window")
        return [t for t in tasks.all_tasks() if t.id not in before][0]


if __name__ == "__main__":
    unittest.main()

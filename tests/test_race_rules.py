# -*- coding: utf-8 -*-
"""Race mode, round 2 (review R18): the rules the first round missed.

test_race_mode_lostmark_*: a sibling marked lost stays lost; a start racing the decision never overwrites the mark
(the decision and the start's check / job registration / runner spawn are serialised by the race's flock); starting
or continuing a lost sibling is refused. test_race_mode_rules_*: the tie-break is when a sibling's problems settled
(the ledger's own time of that change, not the ledger file's last write), `task hold` on a sibling is refused like
`--race` with `--hold`, a finished task cannot be abandoned and a finished race never reopens.

The R18 reviewer's demos (they passed while each defect existed), with their asserts inverted. Deterministic: no
sleep synchronises anything (see test_race_mode.py)."""
import fcntl
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_race_mode import RaceBase  # noqa: E402

from ccbridge import config, jobs, orch_race, orch_tasks  # noqa: E402
from ccbridge.orch_base import OrchestratorError  # noqa: E402


def _flock_free(path):
    """True when nobody holds the flock on `path` (tried from a new open file description, non-blocking)."""
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(fd)


class TestLostMark(RaceBase):
    def test_race_mode_lostmark_start_racing_the_decision_keeps_the_loser_lost(self):
        """R18 demo 1 inverted: a queued sibling's start (a `tick`) is in its beacon init steps when a `board` in
        another process decides the race: the start is refused, the sibling stays lost, its job never gets a
        runner, and finishing the winner abandons it."""
        rec, _ = self.race(3)
        rid = rec["id"]
        r1, r2, r3 = self.sibs(rec)
        self.release(r2)
        self.assertEqual(r3.status(), "queued")
        real = orch_tasks.run_steps
        seen = {}

        def steps_then_board(job, steps, env, wd):
            seen["board"] = self.cc("board").stdout        # never blocks: the race's lock is not held here
            seen["status_after_board"] = r3.status()
            return real(job, steps, env, wd)

        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(orch_tasks, "run_steps", steps_then_board):
            cfg = config.load()
            with self.assertRaises(OrchestratorError) as cm:
                orch_tasks.start_task(r3, cfg, window=False)
        self.assertIn(f"lost the race to {r2.id}", str(cm.exception))
        self.assertIn(f"race {rid}: {r2.id} won", seen["board"])
        self.assertEqual(seen["status_after_board"], "lost")
        self.assertEqual(r3.data["status"], "lost")                 # not overwritten by the start
        self.assertEqual(r3.status(), "lost")
        job = r3.last_job
        self.assertNotIn(job.status(), jobs.ACTIVE)                 # failed before it got a runner
        self.assertIsNone(job.runner_pid)
        out = self.cc("task", "finish", r2.id).stdout
        self.assertIn(f"task {r3.id} abandoned", out)
        self.assertEqual(r3.status(), "abandoned")
        self.assertFalse(os.path.isdir(r3.data["workdir"]))
        self.assertEqual(r1.status(), "abandoned")

    def test_race_mode_lostmark_spawn_and_status_happen_under_the_race_lock(self):
        """The runner's spawn and the status `active` happen while the race's flock is held, so a decision can
        only come wholly before (the start is refused) or wholly after (its stop reaches a job with a runner)."""
        rec, _ = self.race(3)
        rid = rec["id"]
        r3 = self.sibs(rec)[2]
        lockfile = orch_race.races_dir() / f"{rid}.lock"
        real = jobs.spawn_runner
        held = []

        def spawn(job):
            held.append(not _flock_free(lockfile))
            return real(job)

        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(jobs, "spawn_runner", spawn):
            # a free slot, as when tick starts it (start_task checks max_parallel under the start lock)
            job, _ = orch_tasks.start_task(r3, dict(config.load(), max_parallel=3), window=False)
        self.assertEqual(held, [True])
        self.assertTrue(_flock_free(lockfile))                       # released afterwards
        self.assertEqual(r3.data["status"], "active")
        self.release(r3)

    def test_race_mode_lostmark_start_and_continue_of_a_lost_sibling_are_refused(self):
        rec, _ = self.race(3)
        r1, r2, r3 = self.sibs(rec)
        self.release(r2)
        self.tick()
        self.assertEqual((r1.status(), r3.status()), ("lost", "lost"))
        n1, n3 = len(r1.jobs), len(r3.jobs)
        for t in (r1, r3):
            p = self.cc("task", "continue", t.id, "--no-window", check=False)
            self.assertEqual(p.returncode, 2, p.stdout)
            self.assertIn(f"lost the race to {r2.id}", p.stderr)
        with mock.patch.dict(os.environ, self.env, clear=True):
            with self.assertRaises(OrchestratorError) as cm:
                orch_tasks.start_task(r3, config.load(), window=False)
        self.assertIn(f"lost the race to {r2.id}", str(cm.exception))
        self.assertEqual((r1.status(), r3.status()), ("lost", "lost"))
        self.assertEqual((len(r1.jobs), len(r3.jobs)), (n1, n3))      # no job was even registered
        out = self.tick().stdout                                    # tick starts no lost sibling either
        self.assertNotIn(f"started queued task {r3.id}", out)
        self.assertEqual(r3.status(), "lost")
        # only abandoning the winner clears the mark
        self.cc("task", "abandon", r2.id, "--why", "the orchestrator rejected its work")
        self.assertEqual(r3.status(), "stopped")
        self.cc("task", "continue", r3.id, "--no-window")
        self.assertEqual(r3.status(), "running")
        self.release(r3)


class TestRaceRules(RaceBase):
    def test_race_mode_rules_tie_break_is_when_problems_settled_not_last_write(self):
        """R18 demo 2 inverted: r2 settles first, r1 later, then r2's ledger file is written again (its content
        and settledness unchanged): r2 still wins, it settled first (not the lower index, not the older file)."""
        rec, _ = self.race(2)
        rid = rec["id"]
        r1, r2 = self.sibs(rec)
        self.release(r2)                          # settles first (release waits for its job to end)
        self.release(r1)                          # settles later
        led2 = Path(r2.data["beacon_run"]) / ("ledger" + ".db")
        os.utime(led2, None)                      # a later write to r2's ledger file
        led1 = Path(r1.data["beacon_run"]) / ("ledger" + ".db")
        self.assertLessEqual(os.path.getmtime(led1), os.path.getmtime(led2))
        out = self.tick().stdout
        self.assertIn(f"race {rid}: {r2.id} won", out)
        self.assertEqual(r1.status(), "lost")

    def test_race_mode_rules_settle_time_without_ledger_time_is_recorded_once(self):
        """A ledger that cannot say when it changed: the time ccbridge first saw the sibling settled, recorded once
        in the race record (a later look does not move it)."""
        rec, _ = self.race(2)
        rid = rec["id"]
        sid = rec["siblings"][0]
        with mock.patch.dict(os.environ, self.env, clear=True):
            first = orch_race._settled_at(rid, sid, {"problems": []})
            again = orch_race._settled_at(rid, sid, {"problems": []})
            from_ledger = orch_race._settled_at(rid, sid, {"last_change_ts": 12.5})
        self.assertEqual(first, again)
        self.assertEqual(self.rec(rid)["seen_settled"], {sid: first})
        self.assertEqual(from_ledger, 12.5)
        for t in self.sibs(rec):
            if t.status() == "running":
                self.release(t)

    def test_race_mode_rules_task_hold_on_a_sibling_is_refused(self):
        """R18 demo 3 inverted: `task hold` cannot add a resource to a race sibling after `--race` refused `--hold`."""
        rec, _ = self.race(2)
        r1, r2 = self.sibs(rec)
        for t in (r1, r2):
            p = self.cc("task", "hold", t.id, "kali", check=False)
            self.assertEqual(p.returncode, 2, p.stdout)
            self.assertIn("race", p.stderr)
            self.assertEqual(t.data.get("holds") or [], [])
        self.release(r1)
        self.release(r2)

    def test_race_mode_rules_finished_winner_cannot_be_abandoned_race_stays_finished(self):
        """R18 demo 4 inverted: `task abandon WINNER` after `task finish WINNER` is refused; the winner stays done,
        the race keeps its winner and does not reopen."""
        rec, _ = self.race(2)
        rid = rec["id"]
        r1, r2 = self.sibs(rec)
        self.release(r1)
        self.tick()
        self.cc("task", "finish", r1.id)
        self.assertEqual(r1.status(), "done")
        p = self.cc("task", "abandon", r1.id, "--why", "oops, wrong task id", check=False)
        self.assertEqual(p.returncode, 2, p.stdout)
        self.assertIn("finished task cannot be abandoned", p.stderr)
        self.assertNotIn("reopened", p.stdout)
        self.assertEqual(r1.status(), "done")
        self.assertEqual(self.rec(rid)["winner"], r1.id)
        self.assertEqual(r2.status(), "abandoned")
        self.assertIn(f"winner {r1.id}", self.cc("race", rid).stdout)
        # an abandoned loser cannot be abandoned again either
        p = self.cc("task", "abandon", r2.id, "--why", "once more, by mistake", check=False)
        self.assertEqual(p.returncode, 2, p.stdout)
        # and the record's history never reopens a finished race, whatever calls it
        with mock.patch.dict(os.environ, self.env, clear=True):
            out = orch_race.after_abandon(config.load(), r1, "a direct call")
        self.assertIn("stays finished", out[0])
        self.assertEqual(self.rec(rid)["winner"], r1.id)


if __name__ == "__main__":
    unittest.main()

"""`jobs.Job.status` never reads a job that ended normally as `lost` (P6).

`Job.status` reads the meta (`running`), then checks the runner. A runner that records its end and exits between the
two used to be read as `lost` (its task: `needs_orchestrator`, a spurious board / tick signal). test_status_lost_race_*:
the race made deterministic with a seam on `jobs.pid_alive` (the runner ends inside the check), a runner that really
died still `lost`, and a real task whose slow beacon job ends inside the status read."""
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_resources import R, ResBase, status_on_a_slow_machine  # noqa: E402

from ccbridge import jobs  # noqa: E402


def dead_pid():
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


class TestStatusLostRaceUnit(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.job = jobs.Job(Path(self._td.name) / "20261122-000000-x")
        self.job.dir.mkdir()
        jobs.write_json(self.job.p("meta.json"), {"status": "running", "runner_pid": dead_pid(),
                                                   "created_ts": time.time() - 3600})

    def tearDown(self):
        self._td.cleanup()

    def runner_ends_inside_the_check(self, status="done"):
        real = jobs.pid_alive

        def check(pid, *a, **kw):
            self.job.update(status=status, ended_ts=time.time())     # what the runner does just before it exits
            return real(pid, *a, **kw)
        return mock.patch.object(jobs, "pid_alive", check)

    def test_status_lost_race_runner_ends_between_meta_and_check(self):
        with self.runner_ends_inside_the_check():
            self.assertEqual(self.job.status(), "done")

    def test_status_lost_race_stale_meta_argument(self):
        m = self.job.meta                                   # the board's one read, before the runner ended
        with self.runner_ends_inside_the_check("needs_human"):
            self.assertEqual(self.job.status(m=m), "needs_human")

    def test_status_lost_race_dead_runner_still_lost(self):
        self.assertEqual(self.job.status(), "lost")         # died without recording its end: still lost


class TestStatusLostRaceTask(ResBase):
    def test_status_lost_race_slow_job_ends_inside_the_read(self):
        a = self.holder("a")
        b, _ = self.task("--hold", R)
        self.assertEqual(b.status(), "queued")
        self.release("a")
        self.wait_job(a)
        out = self.tick(extra_env={"FAKE_BEACON_SLEEP": "1"}).stdout       # b's job: 1 s, then ends by itself
        self.assertIn(f"started queued task {b.id}", out)
        self.assertIn(status_on_a_slow_machine(b), ("running", "review"))   # never needs_orchestrator
        self.wait_job(b)
        self.assertEqual(b.status(), "review")


if __name__ == "__main__":
    unittest.main()

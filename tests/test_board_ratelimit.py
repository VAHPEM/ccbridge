# -*- coding: utf-8 -*-
"""Usage-limit waits on `board`, `tick`, `digest` and `doctor` (fake beacon event files in the run's watch.jsonl).
beacon logs {"event": "wait", "kind": "rate_limit", "seconds": N, "until": <epoch>, "reset": "<text>"} while a
session waits for the subscription's usage limit (older beacons: no until / reset), and ends a run that would wait
more than 6 hours with the reason `usage_limit`."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import DETACH, TaskBase  # noqa: E402

from ccbridge import jobunit, tasks  # noqa: E402
from ccbridge import orch_board  # noqa: E402
from test_ccbridge import ROOT  # noqa: E402
from timing_gate.sitecustomize import mark_env, slow_env  # noqa: E402


def hm(ts):
    return time.strftime("%H:%M", time.localtime(ts))


class RateLimitBase(TaskBase):
    def setUp(self):
        super().setUp()
        self.go = self.tmp / "go"
        self.env.update(FAKE_BEACON_WAIT_FILE=str(self.go))     # jobs run until the test creates it

    def running_task(self, repo=None):
        t, _ = self.new_task(repo=repo)
        t = tasks.resolve(t.id)
        self.assertEqual(t.status(), "running")
        return t

    def log(self, t, **ev):
        ev.setdefault("ts", time.time())
        with open(Path(t.data["beacon_run"]) / "watch.jsonl", "a") as fh:
            fh.write(json.dumps(ev) + "\n")

    def wait_event(self, t, until=None, reset=None, seconds=3600.0, ts=None):
        ev = {"event": "wait", "kind": "rate_limit", "seconds": seconds}
        if until is not None:
            ev["until"] = until
        if reset is not None:
            ev["reset"] = reset
        if ts is not None:
            ev["ts"] = ts
        self.log(t, **ev)

    def board(self, extra_env=None):
        return self.cc("board", extra_env=extra_env).stdout

    def warnings(self, out):
        """The board's WARNING lines, less the leftover-process line (jobstray.summary): that one lists every orphan
        of this user started while a test's job ran, so on a loaded Mac (other test workers, other Claude Code jobs)
        it shows up in any test; its own tests are test_stray_noise / test_mast_rev5."""
        return [ln for ln in out.splitlines() if "WARNING" in ln and "process(es) left after a job ended" not in ln]

    def needs(self, out):
        return out.split("NEEDS YOU", 1)[1] if "NEEDS YOU" in out else ""


class TestBoardRateLimit(RateLimitBase):
    def test_board_ratelimit_new_shape_on_task_line_and_once_in_needs_you(self):
        t = self.running_task()
        until = time.time() + 5400
        self.wait_event(t, until=until, reset="12pm (Asia/Saigon)")
        out = self.board()
        line = next(ln for ln in out.splitlines() if ln.strip().startswith(orch_board.named(t.id)))
        self.assertIn(f"waiting for the usage limit, resets {hm(until)} (12pm (Asia/Saigon))", line)
        self.assertIn("running", line)
        needs = self.needs(out)
        self.assertEqual(needs.count(f"{orch_board.named(t.id)}: waiting for the usage limit, resets {hm(until)}"), 1)
        self.assertIn("new jobs would hit the same limit", needs)

    def test_board_ratelimit_old_shape_until_is_event_time_plus_seconds(self):
        t = self.running_task()
        ts = time.time() - 600
        self.wait_event(t, seconds=4000.0, ts=ts)              # an older beacon: no until, no reset
        out = self.board()
        self.assertIn(f"waiting for the usage limit, resets {hm(ts + 4000)}", out)
        self.assertEqual(self.needs(out).count("waiting for the usage limit"), 1)

    def test_board_ratelimit_not_shown_when_over_or_other_waits(self):
        t = self.running_task()
        self.wait_event(t, seconds=60.0, ts=time.time() - 120)     # old shape, already over
        self.assertNotIn("usage limit", self.board())
        self.wait_event(t, until=time.time() - 5)                  # new shape, reset passed: a session runs again
        self.assertNotIn("usage limit", self.board())
        self.log(t, event="wait", kind="crash", seconds=600.0)     # a crash backoff is no usage limit
        self.assertNotIn("usage limit", self.board())
        self.wait_event(t, until=time.time() + 3600)
        self.log(t, event="session", n=2, result={"subtype": "success"}, gate={"action": "allow", "why": "x"})
        self.assertNotIn("usage limit", self.board())              # a session ended after the wait: it is over

    def tick_during(self, act, wait=40, extra_env=None):
        """A `tick --wait` that runs while `act()` happens (after its baseline) -> (exit code, stdout, seconds)."""
        mark = self.tmp / f"baseline-{time.monotonic_ns()}"
        env = dict(self.env, **(extra_env or {}))
        env.update(mark_env([("ccbridge.cli_board", "_tick_baseline", mark)], str(ROOT)))
        p = subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", "tick", "--wait", str(wait), "--interval", "0.3",
                              "--no-window"], env=env, cwd=str(self.tmp), stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 60
        while not mark.exists() and p.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)                                       # the event: the tick has taken its baseline
        self.assertTrue(mark.exists(), "the tick never took its baseline")
        self.assertIsNone(p.poll())
        start = time.time()
        act()
        out, err = p.communicate(timeout=wait + 30)
        return p.returncode, out + err, time.time() - start

    def test_board_ratelimit_tick_signals_once_when_a_job_enters_the_wait(self):
        t = self.running_task()
        until = time.time() + 3600
        rc, out, took = self.tick_during(lambda: self.wait_event(t, until=until, reset="3pm (Asia/Saigon)"))
        self.assertEqual(rc, 0, out)
        self.assertLess(took, 30)                                  # it woke on the wait, not at --wait 40
        self.assertIn(f"{orch_board.named(t.id)}: waiting for the usage limit, resets {hm(until)}", out)
        q = self.tick(wait=2)                                       # the same wait goes on: no new signal
        self.assertEqual(q.returncode, 3, q.stdout + q.stderr)
        self.assertIn("waiting for the usage limit", q.stdout)      # still shown
        rc, out, took = self.tick_during(lambda: None, wait=4)      # nor during a longer tick
        self.assertEqual(rc, 3, out)
        self.assertGreater(took, 0.5)

        def again():                                                # another attempt hit the limit: a new wait
            self.log(t, event="session", n=2, result={"subtype": "error"}, gate={})
            self.wait_event(t, until=until + 1800)
        rc, out, took = self.tick_during(again)
        self.assertEqual(rc, 0, out)
        self.assertLess(took, 30)
        self.assertIn(f"resets {hm(until + 1800)}", out)

    def test_load_robust_tick_slow_start_still_wakes_on_the_wait(self):
        # a loaded machine: the tick takes 3.5 s to take its baseline, past the old fixed 3 s sleep
        t = self.running_task()
        until = time.time() + 3600
        rc, out, took = self.tick_during(lambda: self.wait_event(t, until=until), extra_env=slow_env(3.5, str(ROOT)))
        self.assertEqual(rc, 0, out)
        self.assertLess(took, 30)
        self.assertIn(f"{orch_board.named(t.id)}: waiting for the usage limit, resets {hm(until)}", out)

    def test_board_ratelimit_ended_usage_limit_says_continue_resumes(self):
        until = time.time() + 7 * 3600
        env = {"FAKE_BEACON_SCENARIO": "usage_limit", "FAKE_BEACON_UNTIL": str(until),
               "FAKE_BEACON_RESET": "9pm (Asia/Saigon)"}
        self.go.write_text("go\n")
        t, _ = self.new_task(extra_env=env)
        self.cc("wait", tasks.resolve(t.id).last_job.id, "--timeout", "120", "--interval", "0.1", check=False)
        t = tasks.resolve(t.id)
        self.assertEqual(t.status(), "needs_orchestrator")
        out = self.board()
        line = next(ln for ln in out.splitlines() if ln.strip().startswith(orch_board.named(t.id)))
        self.assertIn("ended at the usage limit", line)
        self.assertIn(f"{orch_board.named(t.id)}: ended at the usage limit (resets {hm(until)} (9pm (Asia/Saigon))): "
                      f"`ccbridge task continue {t.id}` after the reset resumes it", out)
        self.assertNotIn("waiting for the usage limit", out)       # it no longer waits: it ended
        self.assertEqual(self.warnings(out), [], out)
        dig = self.cc("digest", t.last_job.id).stdout
        self.assertIn("USAGE LIMIT: ended at the usage limit", dig)
        self.assertIn(f"ccbridge task continue {t.id}", dig)
        self.cc("task", "continue", t.id)                          # after the reset: the same run goes on
        t = tasks.resolve(t.id)
        self.cc("wait", t.last_job.id, "--timeout", "120", "--interval", "0.1", check=False)
        self.assertEqual(tasks.resolve(t.id).status(), "review")
        self.assertNotIn("usage limit", self.board())

    def test_board_ratelimit_ended_without_reset_still_says_how_to_resume(self):
        self.go.write_text("go\n")
        env = {"FAKE_BEACON_SCENARIO": "usage_limit", "FAKE_BEACON_UNTIL": "0"}
        t, _ = self.new_task(extra_env=env)
        self.cc("wait", tasks.resolve(t.id).last_job.id, "--timeout", "120", "--interval", "0.1", check=False)
        out = self.board()
        self.assertIn(f"{orch_board.named(t.id)}: ended at the usage limit: `ccbridge task continue {t.id}` after the reset resumes it",
                      out)

    def test_board_ratelimit_tick_no_start_during_wait(self):
        other = self.tmp / "other"
        other.mkdir()
        one = {"CCBRIDGE_MAX_PARALLEL": "1"}
        a, _ = self.new_task(extra_env=one)
        b, out = self.new_task(repo=other, extra_env=one)
        self.assertEqual(b.status(), "queued", out)
        until = time.time() + 3600
        self.wait_event(a, until=until, reset="4pm (Asia/Saigon)")
        two = {"CCBRIDGE_MAX_PARALLEL": "2"}                        # a slot is free: only the usage limit holds it
        q = self.tick(wait=2, extra_env=two)
        self.assertEqual(q.returncode, 3, q.stdout + q.stderr)       # no signal: nothing started
        self.assertEqual(tasks.resolve(b.id).status(), "queued")
        self.assertIsNone(tasks.resolve(b.id).last_job)
        self.assertIn(f"still queued {b.id}: waiting for the usage limit, resets {hm(until)}", q.stdout)
        self.assertNotIn("started queued task", q.stdout)
        self.log(a, event="session", n=2, result={"subtype": "success"}, gate={"action": "allow", "why": "x"})
        b_go = self.tmp / "b-may-end"                                # b, once started, runs until released
        q = self.tick(wait=0, extra_env=dict(two, FAKE_BEACON_WAIT_FILE=str(b_go)))  # the wait is over: the queue
        #                                                              moves again (its first round starts b; no idle 2 s)
        self.assertIsNotNone(tasks.resolve(b.id).last_job, q.stdout + q.stderr)
        self.assertEqual(tasks.resolve(b.id).status(), "running")
        b_go.write_text("go\n")
        self.cc("wait", tasks.resolve(b.id).last_job.id, "--timeout", "120", "--interval", "0.1", check=False)
        self.assertEqual(tasks.resolve(b.id).status(), "review")

    def test_board_ratelimit_digest_shows_the_live_wait(self):
        t = self.running_task()
        until = time.time() + 3600
        self.wait_event(t, until=until)
        dig = self.cc("digest", t.last_job.id).stdout
        self.assertIn(f"USAGE LIMIT: waiting for the usage limit, resets {hm(until)}; new jobs would hit the same "
                      "limit", dig)


class TestBoardRateLimitHeader(RateLimitBase):
    def test_board_ratelimit_header_warns_while_a_live_job_waits(self):
        self.configure("max_parallel=3")
        t = self.running_task()
        other = self.tmp / "other"
        other.mkdir()
        u = self.running_task(repo=other)
        self.assertEqual(self.warnings(self.board()), [])
        until = time.time() + 3600
        self.wait_event(t, until=until, reset="1pm (Asia/Saigon)")
        out = self.board()
        head = out.splitlines()[:2]
        self.assertTrue(head[0].startswith("ccbridge board"))
        self.assertIn("WARNING: 1 job(s) waiting for the usage limit", head[1])
        self.assertIn(t.id, head[1])
        self.assertNotIn(u.id, head[1])
        self.assertIn(f"resets {hm(until)}", head[1])
        self.assertIn("new jobs would hit the same limit", head[1])
        self.wait_event(u, seconds=7200.0)                           # old shape on the second job
        head = self.board().splitlines()[1]
        self.assertIn("WARNING: 2 job(s) waiting for the usage limit", head)

    def test_board_ratelimit_header_gone_after_the_reset(self):
        self._header_gone_after_the_reset()

    def test_load_robust_header_slow_board(self):
        # a loaded machine: each board takes 2.5 s to start, past the old 2 s until the reset
        self._header_gone_after_the_reset(board_env=slow_env(2.5, str(ROOT)))

    def _header_gone_after_the_reset(self, board_env=None):
        t = self.running_task()
        self.wait_event(t, until=time.time() + 600)
        self.assertTrue(self.warnings(self.board(board_env)))
        # the clock passes the reset: the same event, its `until` now behind the wall clock (no fixed sleep racing a
        # slow board render against a 2 s reset)
        watch = Path(t.data["beacon_run"]) / "watch.jsonl"
        lines = watch.read_text().splitlines()
        ev = json.loads(lines[-1])
        self.assertEqual(ev["event"], "wait")
        ev["until"] = time.time() - 1
        watch.write_text("\n".join(lines[:-1] + [json.dumps(ev)]) + "\n")
        self.assertEqual(self.warnings(self.board(board_env)), [])

    def test_board_ratelimit_header_doctor_warns(self):
        t = self.running_task()
        until = time.time() + 3600
        self.wait_event(t, until=until)
        out = self.cc("doctor", check=False).stdout
        row = next((ln for ln in out.splitlines() if "usage limit" in ln), "")
        self.assertTrue(row.startswith("WARN"), out)
        self.assertIn("new jobs would hit the same limit", row)
        self.assertIn(t.id, row)
        self.go.write_text("go\n")
        self.cc("wait", t.last_job.id, "--timeout", "120", "--interval", "0.1", check=False)
        self.assertNotIn("usage limit", self.cc("doctor", check=False).stdout)


# `sitecustomize` of the job's runner. The suite may run in a job's unit itself (a worker's, config `job_units`): all it starts is in that
# unit, and the sweep leaves a unit's processes to the unit. The suite's own unit counts as none here; any other one still counts.
NO_UNIT = """from ccbridge import jobunit
real = jobunit.in_unit
jobunit.in_unit = lambda pid: real(pid) and jobunit.cgroup(pid) != %r
"""


class TestBoardRateLimitUnderLoad(RateLimitBase):
    """A loaded Mac: some other process of this user (another test worker's, another Claude Code job's) is orphaned
    while this test's job runs. The job's end sweep lists it (jobstray: outside the job's dir, not killed) and
    `board` adds the leftover-process WARNING line, which the usage-limit test used to take for its own."""

    def foreign_orphan(self):
        p = subprocess.Popen(["/bin/sh", "-c", "sleep 300 >/dev/null 2>&1 & echo $!"], cwd="/tmp",
                             stdout=subprocess.PIPE, text=True, start_new_session=True)
        pid = int(p.communicate(timeout=30)[0].split()[0])
        self.addCleanup(self._kill, pid)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:          # the event: its shell is gone, another process adopted it
            r = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True)
            if r.stdout.strip() not in ("", str(p.pid)):
                return pid
            time.sleep(0.05)
        self.fail(f"pid {pid} never became an orphan")

    @staticmethod
    def _kill(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def test_under_load_board_ratelimit_ended_usage_limit_with_a_foreign_orphan(self):
        until = time.time() + 7 * 3600
        site = self.tmp / "site"
        site.mkdir()
        (site / "sitecustomize.py").write_text(NO_UNIT % jobunit.cgroup())
        env = {"FAKE_BEACON_SCENARIO": "usage_limit", "FAKE_BEACON_UNTIL": str(until),
               "PYTHONPATH": os.pathsep.join([str(site), str(ROOT)])}
        t, _ = self.new_task(extra_env=env)
        t = tasks.resolve(t.id)
        self.wait_text(Path(str(self.go) + ".waiting"), "")         # the job's child runs (its start is `since`)
        pid = self.foreign_orphan()
        self.go.write_text("go\n")
        self.cc("wait", t.last_job.id, "--timeout", "120", "--interval", "0.1", check=False)
        out = self.board()
        self.assertIn(pid, [s[0] for s in tasks.resolve(t.id).last_job.meta.get("stray") or []], out)
        self.assertIn("process(es) left after a job ended", out)    # the line that broke the old assertion
        self.assertIn(f"{orch_board.named(t.id)}: ended at the usage limit", out)
        self.assertEqual(self.warnings(out), [], out)

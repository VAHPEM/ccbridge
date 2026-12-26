# -*- coding: utf-8 -*-
"""Leftover-process warning (pol-rev5 F4 listing, `jobstray`): one entry per process across jobs, attribution
(a job's kill tag / none / hidden environment), a short board summary with the details in `doctor` / `stray list`,
and `stray ack` (pid + start time, atomic file, refused inside a worker, tagged ones only with --force).

Seams: `jobs.all_jobs` (fake ended jobs), `jobs._ps_rows` (live pids + start times), `jobstray.environments`
(`ps -E` text). The attribution tests that read the real process table start their own processes and kill only
those."""
import contextlib
import io
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import store_both  # noqa: E402
import tmp_owner  # noqa: E402
from ccbridge import cli, config, jobkill, jobs, jobstray, orch_board, proctree  # noqa: E402

ST = "Wed Nov 25 19:23:53 2026"
ST2 = "Wed Nov 25 19:30:00 2026"
TAG_A = "a" * 32


class FakeJob:
    def __init__(self, jid, stray, status="done", tag=None):
        self.id, self.meta = jid, {"stray": stray, "status": status, "kill_tag": tag}


def colima_jobs():
    """Two jobs that both listed the same three Colima processes (the 2026-11-25 board: 6 entries, 3 processes)."""
    procs = [[21224, ST, "limactl usernet -p /x"], [21253, ST, "limactl hostagent --pidfile /y"],
             [21321, ST, "ssh: /Users/v/.lima/colima/ssh.sock [mux]"]]
    return [FakeJob("jobA", [list(p) for p in procs], tag=TAG_A), FakeJob("jobB", [list(p) for p in procs[:2]])]


def rows(starts):
    return {p: ("S", st, "cmd") for p, st in starts.items()}


LIVE = {21224: ST, 21253: ST, 21321: ST}
ENVS = {21224: (ST, "HOME=/Users/v PATH=/usr/bin"), 21253: (ST, "HOME=/Users/v"), 21321: (ST, "")}


class StrayBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tmp_owner.folder("ccb-stray-")
        self.addCleanup(tmp_owner.remove, self.tmp)
        self.env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": self.tmp})
        self.env.start()
        for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE"):
            os.environ.pop(v, None)
        self.jobs, self.live, self.envs = colima_jobs(), dict(LIVE), dict(ENVS)
        for name, fn in (("all_jobs", lambda: self.jobs), ("_ps_rows", lambda a: rows(self.live)),
                         ("_table", lambda: None)):
            p = mock.patch.object(jobs, name, fn)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(jobstray, "environments", lambda: {k: v for k, v in self.envs.items()
                                                                  if self.live.get(k) == v[0]})
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        self.env.stop()

    def cc(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue() + err.getvalue()

    def doctor_rows(self):
        got = []
        cli.stray_rows(lambda level, name, text: got.append((level, name, text)))
        return got


class TestStrayNoiseList(StrayBase):
    def test_stray_noise_list_one_entry_per_process(self):
        ents = jobstray.leftovers()
        self.assertEqual([e["pid"] for e in ents], [21224, 21253, 21321])
        self.assertEqual(ents[0]["jobs"], ["jobA", "jobB"])
        self.assertEqual(ents[2]["jobs"], ["jobA"])

    def test_stray_noise_list_board_prints_short_summary(self):
        text, _ = orch_board.board_items(config.load())
        warn = [ln for ln in text.splitlines() if "left after a job" in ln]
        self.assertEqual(len(warn), 1, text)
        self.assertIn("3 process(es)", warn[0])                 # 3 processes, not 5 / 6 entries
        self.assertIn("ccbridge stray list", warn[0])
        self.assertNotIn("21224", warn[0])                      # details are not on the board
        self.assertLess(len(warn[0]), 260)

    def test_stray_noise_list_doctor_one_line_per_process(self):
        got = [r for r in self.doctor_rows() if r[0] == "WARN"]
        self.assertEqual(len(got), 1)
        lines = [ln for ln in got[0][2].splitlines() if "pid " in ln]
        self.assertEqual(len(lines), 3, got)
        self.assertEqual(sum("pid 21224 " in ln for ln in lines), 1)
        self.assertIn("jobA, jobB", lines[0])

    def test_stray_noise_list_pid_reuse_is_not_listed(self):
        self.live[21224] = ST2                                   # same pid, another process
        self.assertNotIn(21224, [e["pid"] for e in jobstray.leftovers()])

    def test_stray_noise_list_running_job_skipped(self):
        self.jobs = [FakeJob("jobR", [[21224, ST, "x"]], status="running")]
        self.assertEqual(jobstray.leftovers(), [])
        self.assertIsNone(jobstray.summary())

    def test_stray_noise_list_cli(self):
        code, out = self.cc("stray", "list")
        self.assertEqual(code, 0)
        self.assertEqual(len([ln for ln in out.splitlines() if ln.startswith("pid ")]), 3, out)


class TestStrayNoiseAttr(StrayBase):
    def test_stray_noise_attr_kinds(self):
        self.envs[21253] = (ST, f"HOME=/Users/v {proctree.TAG_VAR}={TAG_A}")
        ents = {e["pid"]: e for e in jobstray.attribute(jobstray.leftovers())}
        self.assertEqual(ents[21224]["attr"], ("none",))
        self.assertEqual(ents[21253]["attr"], ("job", "jobA"))
        self.assertEqual(ents[21321]["attr"], ("hidden",))
        self.assertIn("not tied to a job (started while it ran", jobstray.entry_line(ents[21224]))
        self.assertIn("carries job jobA's kill tag", jobstray.entry_line(ents[21253]))
        self.assertIn("environment hidden", jobstray.entry_line(ents[21321]))

    def test_stray_noise_attr_unknown_tag_and_ps_failure(self):
        self.envs[21224] = (ST, f"{proctree.TAG_VAR}={'b' * 32}")
        ents = jobstray.attribute(jobstray.leftovers())
        self.assertEqual(ents[0]["attr"], ("job", "?"))
        ents = jobstray.attribute(jobstray.leftovers(starts=LIVE), envs={}, tags={})
        self.assertEqual({e["attr"] for e in ents}, {("unknown",)})       # vanished between listing and ps -E

    def test_stray_noise_attr_reused_pid_between_listing_and_env(self):
        ents = jobstray.leftovers()
        self.live[21224] = ST2
        self.envs[21224] = (ST2, "HOME=/x")
        self.assertEqual(jobstray.attribute(ents)[0]["attr"], ("unknown",))

    def test_stray_noise_attr_doctor_shows_it(self):
        text = [r for r in self.doctor_rows() if r[0] == "WARN"][0][2]
        self.assertIn("not tied to a job", text)
        self.assertIn("environment hidden", text)

    def test_stray_noise_attr_runner_log_left_line(self):
        lines = jobkill._left_lines([(21224, ST, "limactl usernet")], TAG_A, "jobA", "job ended")
        self.assertEqual(len(lines), 1)
        self.assertIn("LEFT pid 21224", lines[0])
        self.assertIn("not tied to a job", lines[0])


class TestStrayNoiseAttrReal(unittest.TestCase):
    """The real `ps -E` on processes this test starts (and kills)."""

    def test_stray_noise_attr_real_environments(self):
        tag = proctree.new_tag()
        base = {"PATH": "/usr/bin:/bin", "HOME": "/tmp"}
        procs = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], env=e,
                                  start_new_session=True, stdin=subprocess.DEVNULL)
                 for e in (proctree.tagged_env(base, tag), base)]
        procs.append(subprocess.Popen(["/bin/sleep", "60"], env=base, start_new_session=True,
                                      stdin=subprocess.DEVNULL))
        try:
            time.sleep(0.3)
            table = proctree.ps_table()
            ents = [{"pid": p.pid, "start": proctree._start(table[p.pid]), "cmd": "x", "jobs": ["J"]} for p in procs]
            got = [e["attr"] for e in jobstray.attribute(ents, tags={tag: "J"})]
            self.assertEqual(got[0], ("job", "J"))
            self.assertEqual(got[1], ("none",))
            if sys.platform == "darwin":
                self.assertEqual(got[2], ("hidden",))         # a platform binary: no environment shown
        finally:
            for p in procs:
                p.kill()
                p.wait()


class TestStrayNoiseAck(StrayBase):
    def ackfile(self):
        return Path(self.tmp) / "stray_ack.json"

    def test_stray_noise_ack_silences_board_and_doctor(self):
        code, out = self.cc("stray", "ack", "--all")
        self.assertEqual(code, 0, out)
        self.assertIsNone(jobstray.summary())
        self.assertEqual([r[0] for r in self.doctor_rows()], ["INFO"])
        data = store_both.doc(self.ackfile())
        self.assertEqual({(r["pid"], r["start"]) for r in data["acked"]}, set(LIVE.items()))
        self.assertEqual([p.name for p in Path(self.tmp).iterdir() if ".tmp" in p.name], [])   # write_json: atomic

    def test_stray_noise_ack_some_pids(self):
        self.assertEqual(self.cc("stray", "ack", "21224")[0], 0)
        self.assertIn("2 process(es)", jobstray.summary())
        code, out = self.cc("stray", "list")
        self.assertNotIn("pid 21224 ", out)
        self.assertIn("1 acknowledged", out)
        self.assertIn("ACKNOWLEDGED", self.cc("stray", "list", "--all")[1])

    def test_stray_noise_ack_reused_pid_not_covered(self):
        self.cc("stray", "ack", "--all")
        self.live[21224] = ST2                                  # pid reused by another process ...
        self.jobs.append(FakeJob("jobC", [[21224, ST2, "other"]]))   # ... that a later job listed
        s = jobstray.summary()
        self.assertIsNotNone(s)
        self.assertIn("1 process(es)", s)

    def test_stray_noise_ack_tagged_refused_without_force(self):
        self.envs[21253] = (ST, f"{proctree.TAG_VAR}={TAG_A}")
        code, out = self.cc("stray", "ack", "21253")
        self.assertEqual(code, 1, out)
        self.assertIn("--force", out)
        self.assertFalse(self.ackfile().exists())
        code, out = self.cc("stray", "ack", "--all")              # --all skips it too
        self.assertIn("not acknowledged: pid 21253", out)
        self.assertIn("1 process(es)", jobstray.summary())
        self.assertEqual(self.cc("stray", "ack", "--force", "21253")[0], 0)
        self.assertIsNone(jobstray.summary())

    def test_stray_noise_ack_unknown_attribution_refused(self):
        self.envs.clear()
        code, out = self.cc("stray", "ack", "21224")
        self.assertEqual(code, 1, out)
        self.assertIn("attribution unknown", out)

    def test_stray_noise_ack_refused_inside_worker(self):
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            code, out = self.cc("stray", "ack", "--all")
        self.assertEqual(code, 2)
        self.assertIn("refused", out)
        self.assertFalse(self.ackfile().exists())
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            self.assertEqual(self.cc("stray", "list")[0], 0)       # reading stays allowed

    def test_stray_noise_ack_usage_and_unlisted_pid(self):
        self.assertEqual(self.cc("stray", "ack")[0], 2)
        code, out = self.cc("stray", "ack", "999999")
        self.assertEqual(code, 1)
        self.assertIn("not listed", out)

    def test_stray_noise_ack_missing_and_corrupt_file(self):
        self.assertEqual(jobstray.acks(), ({}, None))
        self.ackfile().write_text("{not json")
        acked, problem = jobstray.acks()
        self.assertEqual(acked, {})
        self.assertIn("unreadable", problem)
        self.assertIn("3 process(es)", jobstray.summary())             # corrupt: everything warned again
        self.assertTrue(any(r[1] == "stray ack file" for r in self.doctor_rows()))
        self.assertEqual(self.cc("stray", "ack", "21224")[0], 0)
        self.assertEqual(jobstray.acks()[1], None)
        self.assertEqual((Path(self.tmp) / "stray_ack.json.corrupt").read_text(), "{not json")
        self.ackfile().write_text('{"acked": "x"}')
        self.assertIn("malformed", jobstray.acks()[1])

    def test_stray_noise_ack_drops_dead_entries(self):
        self.cc("stray", "ack", "21224")
        del self.live[21224]
        self.cc("stray", "ack", "21253")
        pids = [r["pid"] for r in store_both.doc(self.ackfile())["acked"]]
        self.assertEqual(pids, [21253])


if __name__ == "__main__":
    unittest.main()

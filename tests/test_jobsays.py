# -*- coding: utf-8 -*-
"""A worker's ideas (`jobsays`): bounded, read as data, and shown with the job's end through the real runner."""
import json
import os
import shlex
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ccbridge import jobs, jobsays, logs, tasks  # noqa: E402
from tests import test_ccbridge  # noqa: E402
from tests.test_jobhand import leave  # noqa: E402
from tests.test_problem_cmds import ProblemBase  # noqa: E402

JOB = "20261231-000000-x"
BIN = Path(__file__).resolve().parent.parent / "bin" / "ccbridge"


class Inbox(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": d.name})
        p.start()
        self.addCleanup(p.stop)

    def test_limits_of_the_writer(self):
        jobsays.put_idea(JOB, "y" * 400, "a.py:3")
        for bad in ("x" * 401, " \u202e"):
            with self.assertRaises(logs.LogError):
                jobsays.put_idea(JOB, bad)
        for _ in range(4):
            jobsays.put_idea(JOB, "more")
        with self.assertRaises(logs.LogError):
            jobsays.put_idea(JOB, "a sixth")
        self.assertEqual(jobsays.ideas(JOB)[0][0], {"text": "y" * 400, "file": "a.py:3"})

    def test_planted_files_are_left_out_and_cut(self):
        for n in range(4):
            jobsays.put_idea(JOB, f"idea {n}")
        d = logs.inbox() / JOB
        for k in (1, 2):
            os.unlink(d / f"idea-{k}.json")
        os.symlink("/etc/passwd", d / "idea-1.json")
        os.mkfifo(d / "idea-2.json")
        (d / "idea-3.json").write_text("x" * 9000)
        (d / "idea-4.json").write_text(json.dumps({"text": "z\u202e\n" + "y" * 900, "file": 7}))
        got, bad = jobsays.ideas(JOB)
        self.assertEqual(got, [{"text": "z " + "y" * 398, "file": None}])
        self.assertEqual(len(bad), 3)


class RealEnd(test_ccbridge.Base):
    def test_an_idea_comes_with_the_end_of_the_job(self):
        run = f"{shlex.quote(str(BIN))} log --kind idea --file a.py 'the parser reads $(id) twice'"
        self.cc_done("run", "--cwd", str(self.project), "--prompt", "first", extra_env={"FAKE_CLAUDE_RUN": run})
        found = list((self.home / "jobs").glob("*/result.json"))
        self.assertEqual(len(found), 1)
        self.assertEqual(json.loads(found[0].read_text()).get("ideas"), [{"text": "the parser reads $(id) twice", "file": "a.py"}])
        self.assertIn('"the parser reads $(id) twice" (file "a.py")', self.cc("digest", found[0].parent.name).stdout)

    def test_the_digest_shows_the_handoff_of_a_single_job(self):
        self.cc_done("run", "--cwd", str(self.project), "--prompt", "first", extra_env={"FAKE_CLAUDE_RUN": "export CLAUDE_CODE_SESSION_ID=sess-1; " + leave()})
        [found] = (self.home / "jobs").glob("*/result.json")
        self.assertIn('would look next at: "the lexer"', self.cc("digest", found.parent.name).stdout)


class RealEndBare(ProblemBase):
    def test_the_digest_shows_the_handoff_of_a_bare_supervised_job(self):
        ck, d = self.tmp / "ck.md", self.tmp / "bare"
        ck.write_text("# T\n\n- make work.txt\n")
        d.mkdir()
        self.cc("beacon", "--cwd", str(d), "--checklist", str(ck), "--no-window", "--wait", "60",
                extra_env={"FAKE_BEACON_SESSIONS": json.dumps([leave()])}, check=False)
        [found] = (self.home / "jobs").glob("*/result.json")
        out = self.cc("digest", found.parent.name).stdout
        self.assertIn("BEACON JOB", out)
        self.assertIn('would look next at: "the lexer"', out)


class TaskEnd(ProblemBase):
    def test_the_line_of_the_end_counts_the_ideas_once_and_never_quotes_them(self):
        cmd = f"{shlex.quote(str(BIN))} log --kind idea --file a.py 'the parser reads $(id) twice'"
        env = {"FAKE_BEACON_SESSIONS": json.dumps([cmd])}
        t, _ = self.new_task(None, env)
        self.tick(extra_env=env)
        jid = tasks.resolve(t.id).last_job.id
        first = self.cc("watch", "--all", "--rounds", "3", "--interval", "0.1", "--no-window", check=False).stdout
        self.assertEqual(first.count(f"1 idea(s) of the worker: `ccbridge digest {jid}`"), 1, first)
        self.assertNotIn("$(id)", first)
        self.assertIn('"the parser reads $(id) twice" (file "a.py")', self.cc("digest", jid).stdout)
        self.assertIn('"the parser reads $(id) twice" (file "a.py")', self.cc("task", "show", t.id).stdout)

    def test_a_dead_runner_does_not_lose_them(self):
        hold = self.tmp / "hold"
        cmd = f"{shlex.quote(str(BIN))} log --kind idea 'the lexer $(id) leaks'"
        t, _ = self.new_task(None, {"FAKE_BEACON_WAIT_FILE": str(hold), "FAKE_BEACON_SESSIONS": json.dumps([cmd])})
        self.wait_text(self.tmp / "hold.waiting", "\n")
        j = tasks.resolve(t.id).last_job
        os.kill(int((j.dir / "runner.pid").read_text().split()[0]), signal.SIGKILL)
        hold.write_text("go")
        end = time.time() + 60
        while time.time() < end and tasks.resolve(t.id).last_job.status() in jobs.ACTIVE:
            time.sleep(0.05)
        self.assertEqual(tasks.resolve(t.id).last_job.status(), "lost")
        first = self.cc("watch", "--all", "--rounds", "2", "--interval", "0.1", "--no-window", check=False).stdout
        self.assertEqual(first.count("1 idea(s) of the worker"), 1, first)
        self.assertNotIn("$(id)", first)
        for show in (("digest", j.id), ("task", "show", t.id)):
            self.assertIn('"the lexer $(id) leaks"', self.cc(*show).stdout)

    def test_lab_or_untrusted_work_marks_them(self):
        got = {}
        with mock.patch.object(jobsays, "ideas", return_value=([{"text": "x", "file": None}], [])):
            jobsays.take(mock.Mock(id=JOB), {"allow_labhand": True}, got)
        self.assertIn("from untrusted or lab work", jobsays.quoted(got)[0])


if __name__ == "__main__":
    unittest.main()

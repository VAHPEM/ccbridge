# -*- coding: utf-8 -*-
"""The handoff (`jobhand`): its form, and what each kind of end leaves, through the real runner with a stand-in for beacon and Claude Code."""
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ccbridge import contract, jobhand, jobs, jobsays, jobversion, logs, tasks  # noqa: E402
from tests.test_problem_cmds import ProblemBase  # noqa: E402

JOB = "20261231-000000-x"
BIN_PATH = Path(__file__).resolve().parent.parent / "bin" / "ccbridge"
BIN = shlex.quote(str(BIN_PATH))
FORM = {"done": {"P1": "the parser keeps `$(id)`"}, "measured": [{"what": "tests/test_p.py: 3 passed", "target": "Linux"}],
        "untested": ["macOS"], "decided": [], "next": ["the lexer"]}


def leave(form=None):
    return f"printf %s {shlex.quote(json.dumps(form or FORM))} | {BIN} log --kind handoff"


class Form(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": d.name})
        p.start()
        self.addCleanup(p.stop)

    def test_the_writer_refuses_what_is_not_the_form(self):
        for bad in ({}, dict(FORM, more=[]), dict(FORM, done=["P1"]), dict(FORM, done={"x": "y"}), dict(FORM, next=["n" * 301]),
                    dict(FORM, next=["n"] * 13), dict(FORM, next=[3]), dict(FORM, measured=["all green"])):
            with self.assertRaises(logs.LogError):
                jobhand.put(JOB, json.dumps(bad), "s1")
        for sid in (None, "", "../x", "a/b"):
            with self.assertRaises(logs.LogError):
                jobhand.put(JOB, json.dumps(FORM), sid)
        self.assertEqual(jobhand.found(JOB), [])

    def test_a_later_one_replaces_and_a_planted_one_is_named(self):
        jobhand.put(JOB, json.dumps(dict(FORM, next=[])), "s1")
        jobhand.put(JOB, json.dumps(FORM), "s1")
        d = logs.inbox() / JOB
        os.symlink("/etc/passwd", d / "handoff-s2.json")
        (d / "handoff-s3.json").write_text(json.dumps(dict(FORM, next=["n\u202e" * 900])))
        got = {s: (h, bad) for s, h, bad in jobhand.found(JOB)}
        self.assertEqual(got["s1"], (FORM, None))
        self.assertIsNone(got["s2"][0])
        self.assertIn("left out", got["s2"][1])
        self.assertEqual(got["s3"][0]["next"], ["n" * 300])


    def test_a_prompt_gets_the_newest_first_within_the_limit(self):
        def one(k, text):
            return {"session": f"s{k}", "job": "j", "end": "done", "handoff": dict(FORM, done={f"P{i}": text for i in range(1, 13)})}
        big = [one(k, "\u6f22" * 300) for k in (1, 2, 3)]
        got = "\n".join(jobhand.shown(big, "THERE"))
        self.assertLess(len(got.encode()), jobhand.MOST + 1000)
        self.assertIn("session s3", got)
        self.assertNotIn("session s2", got)
        self.assertRegex(got, r"- cut: \d+ more line.*whole: THERE$")
        self.assertEqual(sum(x.startswith("  - done") for x in jobhand.shown(big)), 36)       # `task show`: whole
        self.assertNotIn("cut:", "\n".join(jobhand.shown([one(1, "x")], "THERE")))

    def test_sessions_left_out_are_counted_and_old_silent_ones_take_no_place(self):
        def one(i, form):
            return {"job": "j", "end": "ended", "session": f"s{i}", "handoff": form, "missing": None if form else "none"}
        got = jobhand.shown([one(0, None)] + [one(i, FORM) for i in range(1, 6)], "THERE", "REST")
        self.assertEqual([ln.split()[2] for ln in got if ln.startswith("- session")], ["s3", "s4", "s5"])
        self.assertIn("- not shown: 3 more session(s)", got[-1])
        self.assertIn("REST", got[-1])
        got = "\n".join(jobhand.shown([one(i, None) for i in range(3)], "THERE"))
        self.assertEqual((got.count("NO HANDOFF"), "not shown" in got), (3, False))

    def test_it_is_no_part_of_the_jobs_instructions(self):
        t = mock.Mock(id="t1")
        t.read.return_value = json.dumps({"version": 1, "entries": [{"session": "s", "job": "j", "end": "done", "handoff": FORM}]})
        left = jobhand.section(t)
        self.assertIn("the lexer", left)
        plain, told = (contract.beacon_prompt("t1", "the spec", left=x) for x in ("", left))
        self.assertIn("the lexer", told)
        self.assertEqual(jobversion.template(told, "t1", "the spec"), jobversion.template(plain, "t1", "the spec"))


    def test_in_a_box_with_the_store_on(self):
        """There neither config.json nor a job's record can be read (seen in a real one): only the job's two folders are there."""
        home = Path(os.environ["CCBRIDGE_HOME"])
        env = dict(os.environ, CCBRIDGE_KILL_TAG="t" * 20, CLAUDE_CODE_SESSION_ID="s2")

        def log(*args, text=""):
            return subprocess.run([str(BIN_PATH), "log", *args], input=text, env=env, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(log("--kind", "idea", "x").returncode, 0)       # no job at all
        for d in ("jobs", "logs/inbox"):
            (home / d / JOB).mkdir(parents=True)
        got = log("--kind", "idea", "the lexer leaks")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(jobsays.ideas(JOB)[0], [{"text": "the lexer leaks", "file": None}])
        jobhand.put(JOB, json.dumps(FORM), "s1")
        out = log("--kind", "handoff", "--show").stdout
        self.assertIn('would look next at: "the lexer"', out)
        self.assertIn("one that left no handoff is NOT named above", out)
        self.assertEqual(log("--kind", "handoff", text=json.dumps(FORM)).returncode, 0)
        self.assertEqual({s for s, _, _ in jobhand.found(JOB)}, {"s1", "s2"})
        (home / "jobs" / "another").mkdir()
        self.assertNotEqual(log("--kind", "idea", "x").returncode, 0)       # whose it is, is not known


class RealEnds(ProblemBase):
    def entries(self, t):
        return json.loads(t.p(jobhand.FILE).read_text(encoding="utf-8"))

    def test_checkpoint_then_end_then_next_session_and_reviewer(self):
        env = {"FAKE_BEACON_SESSIONS": json.dumps([leave(), ""])}
        t = self.settled_task(extra_env=env)
        doc = self.entries(t)
        self.assertEqual(doc["version"], 1)
        two = doc["entries"][:2]
        self.assertEqual([(e["session"], e["handoff"]) for e in two], [("sess-1", FORM), ("sess-2", None)])
        self.assertIn("without a handoff", two[1]["missing"])
        text = jobhand.section(t)
        self.assertIn("not evidence", text)
        self.assertIn('done P1: "the parser keeps `$(id)`"', text)
        self.assertIn("NO HANDOFF", text)
        self.assertIn("NO HANDOFF", jobhand.section(t, "a-job-whose-runner-died"))
        out = self.cc("review", "new", t.id, "--no-window").stdout
        rev = next(x for x in tasks.all_tasks() if x.data.get("review_of") == t.id)
        spec = rev.read("spec.md")
        self.assertIn(jobhand.CLAIM, spec, out)
        self.assertIn('would look next at: "the lexer"', spec)
        self.tick()

    def test_full_handoffs_do_not_stop_the_next_job(self):
        u, f = "\u6f22" * 300, self.tmp / "form.json"
        f.write_text(json.dumps({"done": {f"P{i}": u for i in range(1, 13)}, "measured": [{"what": u, "target": u}] * 12,
                                 "untested": [u] * 12, "decided": [u] * 12, "next": [u] * 12}))
        env = {"FAKE_BEACON_CRASH": "1", "FAKE_BEACON_SESSIONS": json.dumps([f"{BIN} log --kind handoff < {f}"] * 2)}
        t, _ = self.new_task(None, env)
        self.tick()
        self.assertTrue(all(e["handoff"] for e in self.entries(t)["entries"][:2]))
        log = self.tmp / "extra.log"
        self.cc("task", "continue", t.id, "--no-window", extra_env={"FAKE_BEACON_EXTRA_LOG": str(log)})
        self.wait_text(log, "\n")          # beacon was started with it
        self.assertIn("- cut: ", log.read_text())
        self.tick()

    def test_the_session_after_a_checkpoint_is_told_to_ask_and_gets_it(self):
        log, seen = self.tmp / "extra.log", self.tmp / "seen"
        env = {"FAKE_BEACON_SESSIONS": json.dumps([leave(), f"{BIN} log --kind handoff --show > {seen}"]), "FAKE_BEACON_EXTRA_LOG": str(log)}
        self.settled_task(extra_env=env)
        self.assertIn("begin: `--kind handoff --show`", log.read_text())
        self.assertIn('would look next at: "the lexer"', seen.read_text())

    def test_show_names_a_session_before_that_left_none(self):
        seen = self.tmp / "seen"
        self.settled_task(extra_env={"FAKE_BEACON_SESSIONS": json.dumps([leave(), "true", f"{BIN} log --kind handoff --show > {seen}"])})
        text = seen.read_text()
        self.assertRegex(text, "session sess-2 .*NO HANDOFF, the session ended without a handoff")
        self.assertIn('would look next at: "the lexer"', text)
        self.assertNotIn("sess-3", text)            # the one that asks
        self.assertNotIn("cannot be read", text)

    def test_silent_sessions_push_no_handoff_out_of_show(self):
        seen = self.tmp / "seen"
        ran = [leave(), "true", "true", "true", "true", f"{BIN} log --kind handoff --show > {seen}"]
        t = self.settled_task(extra_env={"FAKE_BEACON_SESSIONS": json.dumps(ran)})
        text = seen.read_text()
        self.assertIn('would look next at: "the lexer"', text)
        self.assertEqual(text.count("NO HANDOFF"), jobhand.SHOWN)
        self.assertRegex(text, r"- not shown: 1 more session\(s\).*the files handoff-\*\.json in ")
        self.assertIn('would look next at: "the lexer"', jobhand.section(t))        # the next job's prompt

    def test_a_review_beside_a_running_job_makes_no_end_up(self):
        hold = self.tmp / "hold"
        t, _ = self.new_task(None, {"FAKE_BEACON_WAIT_FILE": str(hold)})
        try:
            self.wait_text(self.tmp / "hold.waiting", "\n")
            self.cc("review", "new", t.id, "--no-window")
            self.assertEqual(tasks.resolve(t.id).last_job.status(), "running")
            rev = next(x for x in tasks.all_tasks() if x.data.get("review_of") == t.id)
            self.assertNotIn("NO HANDOFF", rev.read("spec.md"))
        finally:
            hold.write_text("go")
        self.tick()

    def test_a_crash_keeps_the_handoff_and_a_stop_without_one_is_said(self):
        t, _ = self.new_task(None, {"FAKE_BEACON_CRASH": "1", "FAKE_BEACON_SESSIONS": json.dumps([leave()])})
        self.tick()
        e = self.entries(t)["entries"][0]
        self.assertEqual((e["end"], e["handoff"]), ("failed", FORM))
        hold, log = self.tmp / "hold", self.tmp / "extra.log"
        self.cc("task", "continue", t.id, "--no-window", extra_env={"FAKE_BEACON_EXTRA_LOG": str(log), "FAKE_BEACON_WAIT_FILE": str(hold), "FAKE_BEACON_SESSIONS": '[""]'})
        self.wait_text(self.tmp / "hold.waiting", "\n")
        self.assertIn('would look next at: "the lexer"', log.read_text())
        self.cc("stop", t.last_job.id)
        end = time.time() + 30
        while time.time() < end and not any(x["end"] == "stopped" for x in self.entries(t)["entries"]):
            time.sleep(0.05)
        got = [x for x in self.entries(t)["entries"] if x["end"] == "stopped"]
        self.assertTrue(got)
        self.assertTrue(all(x["handoff"] is None and x["missing"] for x in got))

    def test_a_runner_that_died_is_said_in_task_show(self):
        t, _ = self.new_task(None, {"FAKE_BEACON_CRASH": "1", "FAKE_BEACON_SESSIONS": json.dumps([leave()])})
        self.tick()
        self.assertIn('would look next at: "the lexer"', self.cc("task", "show", t.id).stdout)
        hold = self.tmp / "hold"
        self.cc("task", "continue", t.id, "--no-window", extra_env={"FAKE_BEACON_WAIT_FILE": str(hold)})
        self.wait_text(self.tmp / "hold.waiting", "\n")
        j = tasks.resolve(t.id).last_job
        os.kill(int((j.dir / "runner.pid").read_text().split()[0]), signal.SIGKILL)
        hold.write_text("go")
        end = time.time() + 60
        while time.time() < end and tasks.resolve(t.id).last_job.status() in jobs.ACTIVE:
            time.sleep(0.05)
        self.assertEqual(tasks.resolve(t.id).last_job.status(), "lost")
        out = self.cc("task", "show", t.id).stdout
        self.assertRegex(out, f"of job {j.id} .*NO HANDOFF, its runner recorded none")
        self.assertIn('would look next at: "the lexer"', out)


if __name__ == "__main__":
    unittest.main()

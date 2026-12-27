# -*- coding: utf-8 -*-
"""`task hold TASK --clear --no-lab --why W`: a task with direct lab access (no Mast) gives it back for its next jobs.

test_lab_giveback_next_*: what the next job gets; _refused_*: what is refused, with nothing changed; _mark_*: who still reads
that the task once had the lab (billing, the browser, reviews; the merge rule: `test_merge_rule`)."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_resources import ResBase  # noqa: E402

from ccbridge import billing, labside, leanstart, orch_labback, resources, runner, tasks, testenv_broker, worker_sandbox  # noqa: E402
from ccbridge.orch_base import OperationFailed  # noqa: E402

LAB = "kali,ubuntu-desktop,windows-desktop"
WHY = "the lab part is over"


class TestLabGiveBack(ResBase):
    ENV = {"FAKE_BEACON_CRASH": "1"}

    def setUp(self):
        super().setUp()
        self.log = self.tmp / "setup.log"

    def lab(self, *more, env=None, done=True):
        """A task with direct lab access; its jobs crash, so that work is left for the next one."""
        t, _ = self.task("--allow-labhand", "--hold", LAB, *more, env=dict(self.ENV, FAKE_BEACON_LOG=str(self.log), **(env or {})))
        if done:
            self.wait_job(t)
        return t

    def give(self, t, *more, check=True, env=None):
        return self.cc("task", "hold", t.id, "--clear", "--no-lab", *(more or ("--why", WHY)), check=check, extra_env=env)

    def refused(self, t, text, *more, env=None):
        before, said = t.data, t.read("decisions.md")
        p = self.give(t, *more, check=False, env=env)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn(text, p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual((t.data, t.read("decisions.md")), (before, said))

    def go_on(self, t, check=True):
        p = self.cc("task", "continue", t.id, "--note", "go on", check=check,
                    extra_env=dict(self.ENV, FAKE_BEACON_LOG=str(self.log)))
        if check:
            self.wait_job(t)
        return p

    def setups(self):
        """For each setup-project so far: did it get --allow-labhand?"""
        return ["--allow-labhand" in a for a in map(json.loads, self.log.read_text().splitlines()) if a[0] == "setup-project"]

    def servers(self, t):
        return sorted(json.loads((Path(t.data["workdir"]) / ".mcp.json").read_text())["mcpServers"])

    def test_lab_giveback_next_job_has_no_lab(self):
        t = self.lab()
        self.assertEqual(self.servers(t), ["beacon", "labhand"])
        self.assertIs(t.last_job.meta["allow_labhand"], True)
        first = t.last_job.id
        self.assertIn("gave back its access to the lab", self.give(t).stdout)
        d = t.data
        self.assertEqual((d["allow_labhand"], d["holds"], d["had_labhand"]), (False, [], True))
        self.assertEqual(resources.claims(d), [])               # not `lab tools` either
        self.go_on(t)
        m = t.last_job.meta
        self.assertNotEqual(t.last_job.id, first)
        self.assertEqual((m["allow_labhand"], m.get("holds") or [], m["untrusted"]), (False, [], False))
        self.assertFalse(labside.needed(m))                      # the box of a normal job
        self.assertFalse(leanstart.keeps_plugins(m))
        self.assertFalse(testenv_broker._lab(t.data))
        self.assertEqual(self.setups(), [True, False])           # wired anew
        self.assertEqual(self.servers(t), ["beacon"])
        rules = (Path(t.data["workdir"]) / "CLAUDE.md").read_text()
        self.assertEqual(rules.count("<!-- beacon worker rules -->"), 1)
        self.go_on(t)
        self.assertEqual(len(self.setups()), 2)                  # once is enough

    def test_lab_giveback_next_job_server_list(self):
        """The worker's MCP list, with labhand registered for the user."""
        t = self.lab()
        with mock.patch.object(worker_sandbox, "user_config", lambda where=None: {"mcpServers": {"labhand": {"command": "x"}}}):
            self.assertIn("labhand", worker_sandbox.worker_mcp_servers(t.last_job.meta))
            self.give(t)
            self.go_on(t)
            self.assertNotIn("labhand", worker_sandbox.worker_mcp_servers(t.last_job.meta))

    def test_lab_giveback_next_start_refused_when_the_folder_still_has_labhand(self):
        """A folder that was wired before the task is not ours to change: its own enabled labhand server refuses the start."""
        t = self.lab()
        t.update(pre_wired=True)
        self.give(t)
        own = Path(t.data["workdir"]) / ".claude"
        own.mkdir(exist_ok=True)
        (own / "settings.local.json").write_text('{"enabledMcpjsonServers": ["labhand"]}')
        p = self.go_on(t, check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("still names the labhand server", p.stderr)
        self.assertEqual(t.status(), "failed_to_start")

    def test_lab_giveback_is_recorded(self):
        t = self.lab()
        self.give(t)
        text = t.read("decisions.md").split("\n## ")[-1]
        self.assertIn("hold " + t.id, text)
        self.assertRegex(text, r"\d{4}-\d\d-\d\dT")
        self.assertIn("pane=", text)
        self.assertIn("lab access given back", text)
        self.assertIn(f"was {LAB.replace(',', ', ')}", text)
        self.assertIn(f"Why: {WHY}", text)
        self.assertIn("lab access given back", self.cc("task", "show", t.id).stdout)

    def test_lab_giveback_waiting_task_no_longer_waits(self):
        a = self.lab(env={"FAKE_BEACON_WAIT_FILE": self.go("a")}, done=False)
        b = self.lab(done=False)
        self.assertEqual(b.status(), "queued")
        self.give(b)
        self.tick(extra_env={"FAKE_BEACON_LOG": str(self.log)})
        self.assertIsNotNone(b.last_job)
        self.assertEqual(b.last_job.meta.get("holds") or [], [])
        self.assertEqual(self.setups(), [True, False])
        self.release("a")
        self.wait_job(a)
        self.wait_job(b)

    def test_lab_giveback_failed_teardown_leaves_the_queue(self):
        """The old wiring cannot be taken out: one failed job, then the orchestrator's turn, as after a failed setup-project."""
        a = self.lab(env={"FAKE_BEACON_WAIT_FILE": self.go("a")}, done=False)
        b = self.lab(done=False)
        self.assertEqual(b.status(), "queued")
        b.update(wired=True)                                     # wired by a job before it had to wait
        self.give(b)
        for _ in range(3):
            self.tick(extra_env={"FAKE_BEACON_TEARDOWN_FAIL": "1", "FAKE_BEACON_LOG": str(self.log)})
        d = b.data
        self.assertEqual(len(d["jobs"]), 1)
        self.assertEqual((d["status"], d.get("queued_reason"), d.get("waiting_for")), ("active", None, None))
        self.assertEqual(b.status(), "needs_orchestrator")
        self.assertIn("teardown broke", b.last_job.result["error"])
        self.assertIs(d["rewire"], True)                         # the next try takes it out again
        self.go_on(b)
        self.assertIs(b.data["rewire"], False)
        self.assertEqual(self.setups(), [True, False])
        self.release("a")
        self.wait_job(a)

    def test_lab_giveback_hanging_teardown_is_an_orchestrator_error(self):
        """`tick` catches only an OrchestratorError: anything else would end its whole pass."""
        t = self.lab()
        self.give(t)
        for e in (subprocess.TimeoutExpired("beacon", 120), PermissionError("no")):
            t.update(status="queued", queued_reason="x", waiting_for=["y"])
            with mock.patch.object(orch_labback, "teardown", side_effect=e), self.assertRaises(OperationFailed):
                orch_labback.unwire({}, t)
            d = t.data
            self.assertEqual((d["status"], d["queued_reason"], d["waiting_for"], d["rewire"]), ("active", None, None, True))

    def test_lab_giveback_refused_while_a_job_runs(self):
        t = self.lab(env={"FAKE_BEACON_WAIT_FILE": self.go("a")}, done=False)
        self.refused(t, "is running")
        self.release("a")
        self.wait_job(t)
        self.give(t)

    def test_lab_giveback_refused_for_mast_and_untrusted(self):
        t = self.lab()
        for change, text in (({"mast": {"policy": "p"}}, "Mast"), ({"mast_wiring": {"x": 1}}, "Mast"),
                             ({"mast_auto": {"on": True, "reasons": []}}, "Mast"), ({"untrusted": True}, "untrusted"),
                             ({"mast_auto": {"on": False, "reasons": ["--allow-labhand (x)", "--untrusted: a usb drive"]}},
                              "untrusted")):
            old = {k: t.data.get(k) for k in change}
            t.update(**change)
            self.refused(t, text)
            t.update(**old)

    def test_lab_giveback_refused_without_why_clear_or_access(self):
        t = self.lab()
        self.refused(t, "--why", "--why", "  ")
        p = self.cc("task", "hold", t.id, "--no-lab", "--why", WHY, check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("--no-lab goes with --clear", p.stderr)
        self.assertIs(t.data["allow_labhand"], True)
        self.give(t)
        self.refused(t, "already")
        n, _ = self.task()
        self.wait_job(n)
        self.refused(n, "has no lab access")

    def test_lab_giveback_refused_inside_a_worker(self):
        self.refused(self.lab(), "BEACON_RUN is set", env={"BEACON_RUN": "x"})

    def test_lab_giveback_refused_lab_hold_afterwards(self):
        t = self.lab()
        self.give(t)
        p = self.cc("task", "hold", t.id, "kali", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("new task", p.stderr)
        self.assertEqual(t.data["holds"], [])
        self.cc("task", "hold", t.id, "ollama")
        self.assertEqual(t.data["holds"], ["ollama"])

    def test_lab_giveback_mark_bars_the_api_and_the_browser(self):
        t = self.lab()
        self.give(t)
        d = t.data
        self.assertTrue(billing.untrusted(d))
        self.assertEqual(billing.barred({}, d), "untrusted: subscription")
        with self.assertRaises(billing.Refused):
            billing.task_check(t, "api")
        with mock.patch.object(tasks, "resolve", return_value=t):
            self.assertEqual(billing.barred({}, {"review_of": t.id}), "review of untrusted work: subscription")
        p = self.cc("review", "new", t.id, "--billing", "api", check=False)
        self.assertIn("lab work", p.stderr)
        self.assertTrue(runner.chrome_fields({}, dict(d, beacon_run=None, want_chrome=True))["chrome_lab"])

    def test_lab_giveback_help_says_a_new_task_is_needed(self):
        text = " ".join(self.cc("task", "hold", "--help").stdout.split())
        self.assertIn("--no-lab", text)
        self.assertIn("new task", text)


if __name__ == "__main__":
    unittest.main()

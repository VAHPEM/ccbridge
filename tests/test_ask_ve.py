# -*- coding: utf-8 -*-
"""`ccbridge task ask-ve TASK "QUESTION"` / `--clear`: the one way a run board item becomes Ve's ("Needs you"):
task.json `needs_ve` under the task.json flock, logged in decisions.md, shown by `task show`, refused in a worker."""
import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import Base  # noqa: E402

from ccbridge import jobs, orchestrator, tasks, webruns  # noqa: E402
from ccbridge.orch_base import OrchestratorError  # noqa: E402


class AskVe(Base):
    def setUp(self):
        super().setUp()
        self.t = tasks.new_task("ask ve", repo=str(self.tmp), status="queued")

    def test_ask_ve_set_show_and_clear(self):
        out = self.cc("task", "ask-ve", self.t.id, "Push   the release\nto GitHub?").stdout
        self.assertIn(f"task {self.t.id} waits for Ve: Push the release to GitHub?", out)
        ve = self.t.data["needs_ve"]
        self.assertEqual(ve["question"], "Push the release to GitHub?")
        self.assertRegex(ve["since"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d")
        dec = self.t.read("decisions.md")
        self.assertIn(f"ask-ve {self.t.id}", dec)
        self.assertIn("Ve decides: Push the release to GitHub?", dec)
        show = self.cc("task", "show", self.t.id, check=False).stdout
        self.assertIn("NEEDS VE: Push the release to GitHub?", show)
        out = self.cc("task", "ask-ve", self.t.id, "Spend $20 on the VM?").stdout
        self.assertIn("(Q2); it also waits for Q1", out)
        self.assertEqual(self.t.data["needs_ve"]["question"], "Push the release to GitHub?")      # the older one stays first
        self.assertEqual([a["question"] for a in self.t.data["needs_ve"]["asks"]], ["Push the release to GitHub?", "Spend $20 on the VM?"])
        out = self.cc("task", "ask-ve", self.t.id, "--clear").stdout
        self.assertIn("Ve's decision cleared (Push the release to GitHub?; Spend $20 on the VM?)", out)
        self.assertNotIn("needs_ve", self.t.data)
        self.assertIn("cleared: Push the release to GitHub?; Spend $20 on the VM?", self.t.read("decisions.md"))
        self.assertNotIn("NEEDS VE", self.cc("task", "show", self.t.id, check=False).stdout)
        n = self.t.read("decisions.md").count("## ")
        self.assertIn("nothing waited for Ve", self.cc("task", "ask-ve", self.t.id, "--clear").stdout)
        self.assertEqual(self.t.read("decisions.md").count("## "), n)        # a no-op clear logs nothing

    def test_ask_ve_reaches_the_board_as_ve(self):
        self.cc("task", "ask-ve", self.t.id, "Delete the old backups outside the repo?")
        needs = webruns.runs_doc(str(self.tmp / "runs"))["needs"]
        self.assertEqual([(n["kind"], n["who"], n["text"]) for n in needs if n["run"] == self.t.id],
                         [("decision", "ve", "Delete the old backups outside the repo?")])
        self.cc("task", "ask-ve", self.t.id, "--clear")
        needs = webruns.runs_doc(str(self.tmp / "runs"))["needs"]
        self.assertEqual([n for n in needs if n["who"] == "ve"], [])

    def test_ask_ve_usage_errors(self):
        for args in ([self.t.id], [self.t.id, "q?", "--clear"], [self.t.id, "   "]):
            p = self.cc("task", "ask-ve", *args, check=False)
            self.assertEqual(p.returncode, 2, args)
        self.assertNotIn("needs_ve", self.t.data)
        self.t.update(status="done")
        p = self.cc("task", "ask-ve", self.t.id, "q?", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("is done: nothing waits for Ve's decision", p.stderr)
        self.assertNotIn("needs_ve", self.t.data)

    def test_ask_ve_refused_inside_worker(self):
        for var in ("CLAUDECODE", "BEACON_WATCHDOG"):
            for args in (["q?"], ["--clear"]):
                p = self.cc("task", "ask-ve", self.t.id, *args, check=False, extra_env={var: "1"})
                self.assertEqual(p.returncode, 2, (var, args))
                self.assertIn(f"refused: {var} is set", p.stderr)
        self.assertNotIn("needs_ve", self.t.data)
        self.assertNotIn("Ve decides", self.t.read("decisions.md"))
        with mock.patch.dict("os.environ", {"CLAUDECODE": "1"}), self.assertRaises(OrchestratorError):
            orchestrator.ask_ve(self.t, "q?")

    def test_ask_ve_under_the_task_flock(self):
        """The write holds task.lock: a concurrent writer's field survives, and it waits for a held lock."""
        lock = jobs.locked(self.t.p("task.lock"))
        lock.__enter__()
        done = threading.Event()
        th = threading.Thread(target=lambda: (orchestrator.ask_ve(self.t, "Publish?"), done.set()))
        th.start()
        self.assertFalse(done.wait(0.5))                  # blocked on the flock
        d = json.loads(self.t.p("task.json").read_text())
        d["holds"] = ["kali"]
        jobs.write_json(self.t.p("task.json"), d)          # the lock holder's own change
        lock.__exit__(None, None, None)
        th.join(10)
        self.assertTrue(done.is_set())
        self.assertEqual((self.t.data["holds"], self.t.data["needs_ve"]["question"]), (["kali"], "Publish?"))


if __name__ == "__main__":
    unittest.main()

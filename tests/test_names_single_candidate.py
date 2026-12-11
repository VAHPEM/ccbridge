# -*- coding: utf-8 -*-
"""A short ref held by exactly one repo resolves from a directory outside any repo; two or more candidates still ask
which repo (`names.resolve`)."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_names import NamesBase  # noqa: E402

from ccbridge import names, orch_ident  # noqa: E402


class TestSingleCandidate(NamesBase):
    def setUp(self):
        super().setUp()
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.tmp)                                              # no repo here
        w = mock.patch.object(orch_ident, "whoami", return_value=("unknown", None, "unknown"))
        w.start()
        self.addCleanup(w.stop)

    def test_ref_single_candidate_plan_and_task_resolve(self):
        p = self.plan("only plan")
        t = self.make("a task", plan=p.id)
        self.assertEqual(names.resolve("P1"), p.id)
        self.assertEqual(names.resolve(names.ref(t.id)), t.id)

    def test_ref_single_candidate_req_task_resolves(self):
        t = self.make("req task", req="REQ-38")
        self.assertEqual(names.resolve("REQ-38.T1"), t.id)

    def test_ref_single_candidate_two_repos_still_ask(self):
        self.plan("in ccbridge")
        self.plan("in other", repo=self.repo_dir("other"))
        with self.assertRaises(names.RefError) as e:
            names.resolve("P1")
        self.assertIn("say which repo", str(e.exception))
        self.assertIn("other:P1", str(e.exception))

    def test_ref_single_candidate_unknown_still_refused(self):
        self.plan("only plan")
        with self.assertRaises(names.RefError):
            names.resolve("P9")


if __name__ == "__main__":
    unittest.main()

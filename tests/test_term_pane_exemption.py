# -*- coding: utf-8 -*-
"""R1 F4: the orchestrator-pane exemption of `refuse_inside_worker()` in a REAL pane: the pane-1 environment from
`termlaunch.pane_command`, run under a real PTY host (`termsess.start` -> `ptyhost`, which adds its own kill tag),
argv swapped for a python probe (never claude). A job started from the pane is still refused; the ledger helper's
and a verify's environments carry no pane variables."""
import os
import sys
import unittest
from unittest import mock

from term_helpers import ROOT, TermBase, wait_until

from ccbridge import ledgerio, ptyhost, termlaunch, termsess

PROBE = r"""
import os, sys
sys.path.insert(0, sys.argv[1])
from ccbridge import orch_base, proctree, ptyhost
def verdict(label):
    try:
        orch_base.refuse_inside_worker(); print(label, "ALLOWED")
    except orch_base.OrchestratorError:
        print(label, "REFUSED")
print("HAS_HOST_TAG", os.environ.get(proctree.TAG_VAR) == os.environ.get(getattr(ptyhost, "HOST_TAG_VAR", "-")) != None)
verdict("PANE")
pane = dict(os.environ)
os.environ.update(proctree.tagged_env(pane, proctree.new_tag()))          # a job started from the pane: own tag
verdict("JOB_TAGGED")
for k in ("CCBRIDGE_TERM_TOKEN", "CCBRIDGE_TERM_PANE"):
    os.environ.pop(k, None)                                                # ... and runner.child_env's strip
verdict("JOB_CHILD_ENV")
os.environ.clear(); os.environ.update(pane); os.environ[proctree.TAG_VAR] = "f" * 32   # some other tag
verdict("OTHER_TAG")
print("PROBE_END")
"""


class TestPaneExemption(TermBase):
    def test_pane_exemption_real_pane_under_ptyhost(self):
        real = termlaunch.pane_command(str(self.repo), 1, fresh=True)
        penv = dict(real["env"], CLAUDECODE="1", PYTHONDONTWRITEBYTECODE="1")
        self.assertTrue(penv.get(termlaunch.TOKEN_VAR))

        def cmd(repo_path, pane, *, fresh=False):
            return {"argv": [sys.executable, "-c", PROBE, str(ROOT)], "cwd": real["cwd"], "env": penv}
        termsess.start("probe", str(self.repo), 1, command=cmd)
        out = wait_until(lambda: b"PROBE_END" in termsess.replay("probe", 1) and termsess.replay("probe", 1),
                         timeout=20) or b""
        text = out.decode(errors="replace")
        self.assertIn("HAS_HOST_TAG True", text)
        self.assertIn("PANE ALLOWED", text)
        self.assertIn("JOB_TAGGED REFUSED", text)
        self.assertIn("JOB_CHILD_ENV REFUSED", text)
        self.assertIn("OTHER_TAG REFUSED", text)

    def test_pane_exemption_helper_env_and_run_check_strip_pane_vars(self):
        pane = {"CCBRIDGE_TERM_TOKEN": "a" * 64, "CCBRIDGE_TERM_PANE": "r:1", ptyhost.HOST_TAG_VAR: "b" * 32}
        with mock.patch.dict(os.environ, pane):
            env = ledgerio.helper_env("/nonexistent/bh")
            self.assertEqual(env["PYTHONPATH"], "/nonexistent/bh")
            for k in pane:
                self.assertNotIn(k, env)
            grep = "env | grep -c '^CCBRIDGE_TERM_' || true"
            r = ledgerio.run_check(grep, str(self.repo), 30)
            r2 = ledgerio.run_check(grep, str(self.repo), 30, env=dict(os.environ))
        for res in (r, r2):
            self.assertEqual(res["tail"].strip(), "0")


if __name__ == "__main__":
    unittest.main()

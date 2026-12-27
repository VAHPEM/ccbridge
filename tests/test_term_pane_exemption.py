# -*- coding: utf-8 -*-
"""R1 F4 / R2 A01: the orchestrator-pane exemption of `refuse_inside_worker()` in a REAL pane: the pane-1 environment
from `termlaunch.pane_command`, run under a real PTY host (`termsess.start` -> `ptyhost`, which adds its own kill tag),
argv swapped for a python probe (never claude). The pane passes by ancestry (no token in its env); a job started from
the pane (own tag, or a job-tagged ancestor) is still refused; the ledger helper's and a verify's environments carry
no pane variables. `pane_host_ancestor` on fake ps snapshots: host identity (start time) and foreign tags."""
import os
import sys
import unittest
from unittest import mock

from term_helpers import ROOT, TermBase, wait_until

from ccbridge import ledgerio, orch_base, ptyhost, termlaunch, termsess

PROBE_CAP = 120   # seconds; the wait ends on the host's exit event, this only bounds a hang

PROBE = r"""
import os, sys
sys.path.insert(0, sys.argv[1])
from ccbridge import orch_base, proctree, ptyhost
def verdict(label):
    try:
        orch_base.refuse_inside_worker(); print(label, "ALLOWED")
    except orch_base.OrchestratorError:
        print(label, "REFUSED")
import time
for _ in range(500):                      # the host writes state.json just after it forks us
    if os.getppid() in orch_base._known_pane_hosts():
        break
    time.sleep(0.02)
print("HAS_HOST_TAG", os.environ.get(proctree.TAG_VAR) == os.environ.get(getattr(ptyhost, "HOST_TAG_VAR", "-")) != None)
verdict("PANE")
print("NO_TOKEN", "CCBRIDGE_TERM_TOKEN" not in os.environ)
pane = dict(os.environ)
os.environ.update(proctree.tagged_env(pane, proctree.new_tag()))          # a job started from the pane: own tag
verdict("JOB_TAGGED")
os.environ.clear(); os.environ.update(pane); os.environ[proctree.TAG_VAR] = "f" * 32   # some other tag
verdict("OTHER_TAG")
os.environ.clear(); os.environ.update(pane); os.environ.pop("CLAUDECODE")   # pane 0's shell: the host's tag only
verdict("PANE_SHELL")
os.environ.update(proctree.tagged_env(dict(os.environ), proctree.new_tag()))   # a check without the marker
verdict("CHECK_TAGGED")
os.environ.clear(); os.environ.update(pane)
# a worker job under the pane: its claude carries the job's tag; the worker's command drops it from its own env
import subprocess
inner = ("import os,sys; sys.path.insert(0, sys.argv[1]); os.environ.pop('CCBRIDGE_KILL_TAG', None)\n"
         "from ccbridge import orch_base\n"
         "try:\n    orch_base.refuse_inside_worker(); print('JOB_CHILD ALLOWED')\n"
         "except orch_base.OrchestratorError:\n    print('JOB_CHILD REFUSED')")
mid = "import subprocess,sys; subprocess.run([sys.executable, '-c', sys.argv[1], sys.argv[2]])"
r = subprocess.run([sys.executable, "-c", mid, inner, sys.argv[1]], capture_output=True, text=True,
                   env=proctree.tagged_env(pane, proctree.new_tag()))
print(r.stdout.strip())
print("PROBE_END")
"""


class TestPaneExemption(TermBase):
    def test_pane_exemption_real_pane_under_ptyhost(self):
        real = termlaunch.pane_command(str(self.repo), 1, fresh=True)
        penv = dict(real["env"], CLAUDECODE="1", PYTHONDONTWRITEBYTECODE="1")
        self.assertNotIn(termlaunch.TOKEN_VAR, penv)

        def cmd(repo_path, pane, *, fresh=False):
            return {"argv": [sys.executable, "-c", PROBE, str(ROOT)], "cwd": real["cwd"], "env": penv}
        termsess.start("probe", str(self.repo), 1, command=cmd)
        # replay.bin is written only when the host ends: wait on that event (state.json leaves "running"); the
        # cap only bounds a hang (under load ~40 the probe's imports + host shutdown took over 20 s)
        d = termsess.pane_dir("probe", 1)
        ended = wait_until(lambda: termsess.read_state(d).get("state") not in (None, "running"), timeout=PROBE_CAP)
        out = wait_until(lambda: termsess.replay("probe", 1), timeout=60) or b""
        text = out.decode(errors="replace")
        self.assertTrue(ended, f"probe host did not end in {PROBE_CAP} s: {termsess.read_state(d)} {text!r}")
        self.assertIn("PROBE_END", text, f"state {termsess.read_state(d)}")
        self.assertIn("HAS_HOST_TAG True", text)
        self.assertIn("PANE ALLOWED", text)
        self.assertIn("JOB_TAGGED REFUSED", text)
        self.assertIn("NO_TOKEN True", text)
        self.assertIn("OTHER_TAG REFUSED", text)
        self.assertIn("PANE_SHELL ALLOWED", text)
        self.assertIn("CHECK_TAGGED REFUSED", text)
        self.assertIn("JOB_CHILD REFUSED", text)       # the job-tagged ancestor, though its own env has no tag

    def test_pane_exemption_outside_a_pane_refused_while_a_pane_runs(self):
        def cmd(repo_path, pane, *, fresh=False):
            return {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "cwd": str(self.repo),
                    "env": {"PATH": "/usr/bin:/bin"}}
        termsess.start("probe", str(self.repo), 1, command=cmd)
        try:
            self.assertEqual(len(orch_base._known_pane_hosts()), 1)
            self.assertIsNone(orch_base.pane_host_ancestor())          # this test process is no pane's child
            with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
                with self.assertRaises(orch_base.OrchestratorError):
                    orch_base.refuse_inside_worker()
        finally:
            termsess.stop("probe", 1)

    def fake(self, chain_tags, host_start="Mon Jan  1 00:00:00 2026"):
        """A ps snapshot: os.getpid() -> 1000 -> 2000 (the host) -> 1; tags per pid."""
        me = os.getpid()
        table = {me: (1000, me, "s0", chain_tags.get(me, frozenset()), "py"),
                 1000: (2000, 1000, "s1", chain_tags.get(1000, frozenset()), "claude"),
                 2000: (1, 2000, host_start, chain_tags.get(2000, frozenset()), "python3")}
        hosts = {2000: ("/x", "h" * 32, "Mon Jan  1 00:00:00 2026")}
        return mock.patch.object(orch_base, "_known_pane_hosts", return_value=hosts), (lambda: table)

    def test_pane_host_ancestor_identity_and_tags(self):
        h = frozenset({"h" * 32})
        cases = [({1000: h}, None, "h" * 32),                                  # a pane's claude: allowed
                 ({1000: h | {"j" * 32}}, None, None),                         # a job's claude under it
                 ({2000: frozenset({"j" * 32})}, None, None),                  # a job-tagged "host"
                 ({1000: h}, "Tue Jan  2 00:00:00 2026", None)]                # reused pid: other start time
        for tags, start, want in cases:
            with self.subTest(tags=tags, start=start):
                patch, snap = self.fake(tags, *( [start] if start else []))
                with patch:
                    self.assertEqual(orch_base.pane_host_ancestor(snap), want)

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

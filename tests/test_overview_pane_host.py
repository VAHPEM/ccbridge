# -*- coding: utf-8 -*-
"""The Overview pane (pane "ov" of the pseudo-repo `overview_ids.home()`) under a REAL PTY host (`termsess.start` ->
`ptyhost`, argv swapped for a python probe, never claude): its Claude Code process passes the role gate and
`refuse_inside_worker` for `ccbridge overview watch` (13 Dec: the gate did not know the Overview pane's dir, so the
pane counted as a Eureka whose owner cannot be told and every write was refused, exit 2). A job started from it, a job's
child that dropped its tag, and a forged kill tag stay refused. Each refusal test also checks the pane itself passes
in the same run (a gate that refuses everyone is no pass)."""
import os
import sys
from unittest import mock

from term_helpers import ROOT, TermBase, wait_until

from ccbridge import cli, eureka_role, orch_base, overview_ids, termlaunch, termsess
from ccbridge.orch_base import OrchestratorError

PROBE_CAP = 120   # seconds; bounds a hang only

PROBE = r"""
import contextlib, io, os, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
from ccbridge import cli, orch_base, overview_watch, proctree
overview_watch.watch = lambda *a, **k: 0          # the loop itself is not under test: gate + refusal + lock are
def verdict(label):
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main(["overview", "watch"])
    why = "WORKER" if "not for the worker" in err.getvalue() else "OTHER"
    print(label, "ALLOWED" if code == 0 else f"REFUSED {code} {why}")
for _ in range(500):                              # the host writes state.json just after it forks us
    if os.getppid() in orch_base._known_pane_hosts():
        break
    time.sleep(0.02)
verdict("PANE")
pane = dict(os.environ)
os.environ.update(proctree.tagged_env(pane, proctree.new_tag()))          # a job started from the pane: own tag
verdict("JOB_TAGGED")
os.environ.clear(); os.environ.update(pane); os.environ[proctree.TAG_VAR] = "f" * 32   # a forged tag
verdict("FORGED_TAG")
os.environ.clear(); os.environ.update(pane)
inner = ("import os,sys; sys.path.insert(0, sys.argv[1]); os.environ.pop('CCBRIDGE_KILL_TAG', None)\n"
         "from ccbridge import cli, overview_watch\noverview_watch.watch = lambda *a, **k: 0\n"
         "code = cli.main(['overview', 'watch']); print('JOB_CHILD', 'ALLOWED' if code == 0 else 'REFUSED', code)")
mid = "import subprocess,sys; subprocess.run([sys.executable, '-c', sys.argv[1], sys.argv[2]])"
r = subprocess.run([sys.executable, "-c", mid, inner, sys.argv[1]], capture_output=True, text=True,
                   env=proctree.tagged_env(pane, proctree.new_tag()))
print(r.stdout.strip())
print("PROBE_END")
"""


class TestOverviewPaneHost(TermBase):
    def run_probe(self):
        key, home, pid = overview_ids.key(), overview_ids.home(create=True), overview_ids.PID
        real = termlaunch.pane_command(str(self.repo), 1, fresh=True)
        penv = dict(real["env"], CLAUDECODE="1", PYTHONDONTWRITEBYTECODE="1", CCBRIDGE_TERM_PANE="overview")

        def cmd(repo_path, pane, *, fresh=False, **_kw):
            return {"argv": [sys.executable, "-c", PROBE, str(ROOT)], "cwd": str(home), "env": penv}
        termsess.start(key, str(home), pid, command=cmd)
        d = termsess.pane_dir(key, pid)
        self.assertTrue(overview_ids.is_overview_dir(d))
        ended = wait_until(lambda: termsess.read_state(d).get("state") not in (None, "running"), timeout=PROBE_CAP)
        text = (wait_until(lambda: termsess.replay(key, pid), timeout=60) or b"").decode(errors="replace")
        self.assertTrue(ended, f"probe host did not end in {PROBE_CAP} s: {text!r}")
        self.assertIn("PROBE_END", text)
        return text

    def test_overview_pane_host_claude_passes_overview_watch(self):
        self.assertIn("PANE ALLOWED", self.run_probe())

    def test_overview_pane_host_job_refused(self):
        text = self.run_probe()
        self.assertIn("PANE ALLOWED", text)
        self.assertIn("JOB_TAGGED REFUSED 2 WORKER", text)     # refused as a worker, not by the role gate
        self.assertIn("JOB_CHILD REFUSED 2", text)             # a job-tagged ancestor, though its own env has no tag

    def test_overview_pane_host_forged_tag_refused(self):
        text = self.run_probe()
        self.assertIn("PANE ALLOWED", text)
        self.assertIn("FORGED_TAG REFUSED 2 WORKER", text)

    def test_overview_pane_host_dir_role_passes_as_factory(self):
        """The role of the Overview pane dir by its name; an unknown dir stays unsure (fail closed)."""
        d = termsess.pane_dir(overview_ids.key(), overview_ids.PID)
        self.assertEqual(eureka_role._pane_role_owner(d), ("factory", None, None))
        hosts = {4242: (d, "h" * 32, "Mon Jan  1 00:00:00 2026")}
        with mock.patch.object(orch_base, "_known_pane_hosts", return_value=hosts):
            self.assertFalse(eureka_role.eureka_alive())     # the Overview pane is no Eureka for the gate
            with mock.patch.object(orch_base, "pane_host_ancestor", return_value="h" * 32):
                self.assertEqual(eureka_role.caller_role_owner(), ("factory", None, None))
        other = d.parent / "0123456789abcdef"
        other.mkdir(parents=True, exist_ok=True)
        self.assertEqual(eureka_role._pane_role_owner(other), (None, None, None))

    def test_overview_pane_host_gate_refuses_acts(self):
        """Review F1: the Overview pane reports and relays only (docs/overview.md "Contract: pane"): the gate refuses
        task / ledger / merge / REQ acts for it, with or without CLAUDECODE (ancestry, not env), and still allows
        `overview watch`, talk, `plan priority` (its own --ve-words guard) and reads. The Factory keeps them."""
        d = termsess.pane_dir(overview_ids.key(), overview_ids.PID)
        hosts = {4242: (d, "h" * 32, "Mon Jan  1 00:00:00 2026")}
        p = cli.build_parser()
        acts = [["task", "new", "--repo", "/tmp/x", "--spec", "/tmp/s.md", "--checklist", "/tmp/c.md"],
                ["task", "finish", "T1", "--no-commit"], ["task", "abandon", "T1", "--why", "x"],
                ["accept", "T1", "P1", "--why", "x"], ["reject", "T1", "P1", "--why", "x"],
                ["answer", "T1", "1", "yes", "--why", "x"], ["verify", "T1", "P1", "--accept", "--why", "x"], ["merge", "enqueue", "T1"]]
        allowed = [["overview", "watch"], ["overview"], ["orch", "msg", "repo:x", "hello"], ["board"],
                   ["plan", "priority", "PL1", "high", "--ve-words", "please do this first"], ["task", "list"]]
        for env in ({"CLAUDECODE": "1"}, {}):
            with mock.patch.dict(os.environ, env, clear=False), \
                    mock.patch.object(orch_base, "_known_pane_hosts", return_value=hosts), \
                    mock.patch.object(orch_base, "pane_host_ancestor", return_value="h" * 32):
                if not env:
                    os.environ.pop("CLAUDECODE", None)
                    os.environ.pop("CCBRIDGE_KILL_TAG", None)
                for argv in acts:
                    args = p.parse_args(argv)
                    with self.subTest(env=env, argv=argv):
                        with self.assertRaises(OrchestratorError) as cm:
                            eureka_role.gate(args)
                        self.assertIn("not for the Overview pane", str(cm.exception))
                for argv in allowed:
                    with self.subTest(env=env, argv=argv):
                        eureka_role.gate(p.parse_args(argv))
                with self.assertRaises(OrchestratorError):
                    eureka_role.require("factory", "req ack")
                with self.assertRaises(OrchestratorError):
                    eureka_role.own("REQ1", "req take", ("factory", None, None))
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}), \
                mock.patch.object(orch_base, "_known_pane_hosts", return_value=hosts), \
                mock.patch.object(orch_base, "pane_host_ancestor", return_value="a" * 32):
            eureka_role.gate(p.parse_args(["merge", "enqueue", "T1"]))      # another pane / Cowork: the Factory
            eureka_role.require("factory", "req ack")

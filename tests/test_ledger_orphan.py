# -*- coding: utf-8 -*-
"""A helper timeout kills every process the helper started, also those that moved to a session of their own
(beacon/shellrun.py runs the verify command with start_new_session, so a kill of the helper's process group alone
leaves it running orphaned). VM-free and beacon-free: a fake beacon python stands in for the helper."""
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ccbridge import ledgerio  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from timing_gate.sitecustomize import gate  # noqa: E402
# Each timeout below counts from the moment the verify's own child has written its pid(s) (the timing gate), not from
# a loaded machine's python start: killed earlier, the pid file is short and the test cannot check the kill.

# the verify's own child: a session of its own, and a grandchild (`sleep`) inside that session
SPAWN = ("import subprocess, sys\n"
         "subprocess.Popen(['/bin/sh', '-c', 'echo $$ >> %(pf)s; sleep 30 & echo $! >> %(pf)s; wait'],"
         " start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n")


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:          # reused by someone else's process: ours is gone
        return False
    return True


def _gone(pid, within=5.0):
    end = time.time() + within
    while time.time() < end:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


def _wait_pids(pf, n, within=10.0):
    end = time.time() + within
    while time.time() < end:
        pids = [int(x) for x in pf.read_text().split()] if pf.exists() else []
        if len(pids) >= n:
            return pids
        time.sleep(0.05)
    return pids


class TestLedgerOrphan(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-orphan-"))
        self.pf = self.tmp / "pids"
        self.addCleanup(self.cleanup)

    def cleanup(self):           # never leave a test's sleep behind, whatever the code under test did
        for pid in (int(x) for x in self.pf.read_text().split()) if self.pf.exists() else ():
            try:
                os.kill(pid, 9)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fake_python(self):
        """A stand-in for beacon's python: ignores `-c HELPER payload`, starts its verify child in a session of its
        own (as beacon's shellrun does), then hangs like a verify that outlasts the op's limit."""
        fp = self.tmp / "fake_python"
        fp.write_text(f"#!{sys.executable}\n" + textwrap.dedent(SPAWN % {"pf": self.pf})
                      + "import time\ntime.sleep(30)\n")
        fp.chmod(0o755)
        return str(fp)

    def assert_all_gone(self, pids, what):
        self.assertEqual(len(pids), 2, pids)       # the session leader shell and its `sleep 30`
        for pid in pids:
            self.assertTrue(_gone(pid), f"{what}: process {pid} in its own session survived the timeout")

    def test_ledger_orphan_session_helper_timeout_kills_child(self):
        t0 = []
        with self.assertRaises(ledgerio.LedgerOpError) as cm, gate(self.pf, 2, opened=lambda: t0.append(time.time())):
            ledgerio._run(self.fake_python(), str(self.tmp), str(self.tmp), "add", {}, timeout=1)
        self.assertIn("timed out after", str(cm.exception))
        self.assertLess(time.time() - t0[0], 15)
        self.assert_all_gone(_wait_pids(self.pf, 2, within=0.5), "helper timeout")

    def test_load_robust_orphan_helper_timeout_slow_start(self):
        # a loaded machine: the helper needs 2 s before it starts its verify child, past the 1.5 s limit
        fp = self.tmp / "fake_python"
        fp.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(2)\n" + SPAWN % {"pf": self.pf}
                      + "time.sleep(30)\n")
        fp.chmod(0o755)
        with self.assertRaises(ledgerio.LedgerOpError), gate(self.pf, 2):
            ledgerio._run(str(fp), str(self.tmp), str(self.tmp), "add", {}, timeout=1.5)
        self.assert_all_gone(_wait_pids(self.pf, 2, within=0.5), "helper timeout after a slow start")

    def test_ledger_orphan_session_run_check_kills_child(self):
        """The orchestrator's verify pre-check: a command that detaches a child into its own session."""
        script = self.tmp / "spawn.py"
        script.write_text(SPAWN % {"pf": self.pf} + "import time\ntime.sleep(30)\n")
        with gate(self.pf, 2):
            r = ledgerio.run_check(f"{sys.executable} {script}", str(self.tmp), 1)
        self.assertTrue(r["timed_out"])
        self.assert_all_gone(_wait_pids(self.pf, 2, within=0.5), "run_check timeout")

    def test_ledger_orphan_session_without_ps_kills_the_group(self):
        """ps missing / failing: fall back to the helper's own group (the helper is still killed and reaped)."""
        orig = subprocess.run

        def no_ps(args, *a, **kw):
            if args and os.path.basename(args[0]) == "ps":
                raise FileNotFoundError("ps")
            return orig(args, *a, **kw)

        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
        from unittest import mock
        with mock.patch.object(subprocess, "run", no_ps):
            ledgerio._kill_group(p)
        self.assertIsNotNone(p.returncode)


# R2 F1: the verify daemonizes: a child in a session of its own forks a grandchild into yet another session and
# exits at once, so the grandchild (a python, whose environment macOS shows) is re-parented to pid 1 BEFORE the
# timeout and no ppid walk can find it; only the kill tag in its inherited environment can
DAEMONIZE = textwrap.dedent("""\
    import os, subprocess, sys, time
    subprocess.Popen([sys.executable, '-c',
        "import os, time\\nif os.fork() == 0:\\n    os.setsid()\\n    open(%(pf)r, 'a').write(str(os.getpid()) + '\\\\n')\\n"
        "    time.sleep(30)\\nos._exit(0)"], start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).wait()
    time.sleep(30)
    """)


def _stat(pid):
    return subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()


class TestLedgerOrphanR2(unittest.TestCase):
    setUp, cleanup = TestLedgerOrphan.setUp, TestLedgerOrphan.cleanup

    def reparented(self):
        pids = _wait_pids(self.pf, 1, within=5)
        self.assertEqual(len(pids), 1, pids)
        return pids[0]

    def test_ledger_orphan_r2_f1_helper_timeout_kills_reparented(self):
        fp = self.tmp / "fake_python"
        fp.write_text(f"#!{sys.executable}\n" + DAEMONIZE % {"pf": str(self.pf)})
        fp.chmod(0o755)
        with self.assertRaises(ledgerio.LedgerOpError), gate(self.pf, 1):
            ledgerio._run(str(fp), str(self.tmp), str(self.tmp), "add", {}, timeout=1)
        self.assertTrue(_gone(self.reparented()), "a descendant re-parented to pid 1 survived the helper timeout")

    def test_ledger_orphan_r2_f1_run_check_kills_reparented(self):
        script = self.tmp / "verify.py"
        script.write_text(DAEMONIZE % {"pf": str(self.pf)})
        with gate(self.pf, 1):
            r = ledgerio.run_check(f"{sys.executable} {script}", str(self.tmp), 1)
        self.assertTrue(r["timed_out"])
        self.assertTrue(_gone(self.reparented()), "a descendant re-parented to pid 1 survived the check timeout")

    def test_ledger_orphan_r2_f1_untagged_stranger_untouched(self):
        """A process outside the tree (no tag, not a descendant) is never signalled by a kill."""
        stranger = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
        self.addCleanup(lambda: (stranger.kill(), stranger.wait()))
        script = self.tmp / "verify.py"
        script.write_text(DAEMONIZE % {"pf": str(self.pf)})
        with gate(self.pf, 1):                   # the kill runs with the tagged tree complete
            ledgerio.run_check(f"{sys.executable} {script}", str(self.tmp), 1)
        self.assertIsNone(stranger.poll())
        self.assertFalse(_stat(stranger.pid).startswith("T"))

    def test_ledger_orphan_r2_f1_tags_nest_and_show_in_ps(self):
        """A tagged child of a tagged process keeps both tags, and ps shows them (a python: macOS shows its env)."""
        from ccbridge import proctree
        a, b = proctree.new_tag(), proctree.new_tag()
        env = proctree.tagged_env(proctree.tagged_env(dict(os.environ), a), b)
        q = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], env=env, start_new_session=True)
        self.addCleanup(lambda: (q.kill(), q.wait()))
        time.sleep(0.3)
        row = proctree.ps_table()[q.pid]
        self.assertEqual(row[3], frozenset({a, b}))
        self.assertEqual(proctree.members(proctree.ps_table(), None, a), {q.pid})

    def two_snapshots(self, rows1, rows2):
        """helper + victim, both real processes this test started; `_ps_table` replays two snapshots."""
        helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
        victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
        for q in (helper, victim):
            self.addCleanup(lambda q=q: (q.kill(), q.wait()))
        snaps = iter([rows1(helper.pid, victim.pid), rows2(helper.pid, victim.pid)])
        from unittest import mock
        with mock.patch.object(ledgerio, "_ps_table", lambda: next(snaps)):
            ledgerio._kill_group(helper)
        self.assertIsNotNone(helper.returncode)
        return victim

    def test_ledger_orphan_r2_f2_unverifiable_pid_resumed(self):
        """Seen as a descendant, then in another group, no start time to tell it is the same process: stopped,
        then resumed and not killed (never left stopped)."""
        victim = self.two_snapshots(lambda h, v: {h: (1, h), v: (h, h)}, lambda h, v: {h: (1, h), v: (1, v)})
        self.assertIsNone(victim.poll())
        self.assertFalse(_stat(victim.pid).startswith("T"), _stat(victim.pid))

    def test_ledger_orphan_r2_f2_reused_pid_resumed_not_killed(self):
        """The pid's start time changed between the snapshot that made it a member and the deciding one (reused by
        another process): resumed, never killed."""
        victim = self.two_snapshots(lambda h, v: {h: (1, h, "A", frozenset()), v: (h, h, "T1", frozenset())},
                                    lambda h, v: {h: (1, h, "A", frozenset()), v: (1, v, "T2", frozenset())})
        self.assertIsNone(victim.poll())
        self.assertFalse(_stat(victim.pid).startswith("T"), _stat(victim.pid))

    def test_ledger_orphan_r2_f2_same_identity_new_group_killed(self):
        """A real descendant that moved to a group of its own between snapshots (same start time) is killed."""
        victim = self.two_snapshots(lambda h, v: {h: (1, h, "A", frozenset()), v: (h, h, "T1", frozenset())},
                                    lambda h, v: {h: (1, h, "A", frozenset()), v: (1, v, "T1", frozenset())})
        self.assertEqual(victim.wait(5), -9)

    def test_ledger_orphan_r2_f3_reaped_helper_never_signalled(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        p.communicate()              # reaped: its pid / group may belong to someone else now
        sent = []
        from unittest import mock
        with mock.patch.object(os, "killpg", lambda pid, sig: sent.append(("killpg", pid, sig))), \
                mock.patch.object(os, "kill", lambda pid, sig: sent.append(("kill", pid, sig))):
            ledgerio._kill_group(p)
        self.assertEqual([s for s in sent if s[1] == p.pid], [])


if __name__ == "__main__":
    unittest.main()

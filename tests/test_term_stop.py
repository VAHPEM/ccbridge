"""`termsess.stop` says "stopped" only once the pane's host process is gone: a host that ignores the stop (SIGSTOPped:
nothing but SIGKILL reaches it) is killed, identity-checked; one that survives that is a TermError, and the pane stays
"running" in `status` and in the Terminal API. Harmless children only, temp home."""
import json
import os
import signal
import socket
import subprocess
import sys
import time
import unittest
from unittest import mock

from term_helpers import ServerBase, TermBase, alive, wait_until

from ccbridge import procenv, proctree, ptyhost, termsess


class _Stuck:
    """Shared: start pane 2, SIGSTOP its host, short waits."""

    # A success returns as soon as the host is gone, so it gets KILL_WAIT 30.0; a test expecting stop() to fail
    # passes kill_wait=1.0, so it does not wait out the 30 s before the TermError.
    def stuck_host(self, key, kill_wait=30.0):
        for name, v in (("STOP_WAIT", 0.3), ("TERM_WAIT", 0.3), ("KILL_WAIT", kill_wait)):
            p = mock.patch.object(termsess, name, v, create=True)
            p.start()
            self.addCleanup(p.stop)
        self.assertEqual(termsess.start(key, str(self.repo), 2), "running")
        d = termsess.pane_dir(key, 2)
        st = termsess.read_state(d)
        host, child = st["host_pid"], st["child_pid"]
        for pid in (host, child):
            self.addCleanup(proctree.signal_pid, pid, signal.SIGKILL)
        os.kill(host, signal.SIGSTOP)
        return d, host, child

    def unkillable(self):
        """SIGKILL has no effect (a process stuck in the kernel; one of another user)."""
        return mock.patch.object(proctree, "kill_rooted", lambda *a, **k: [], create=True)


class TestStop(_Stuck, TermBase):
    KEY = "k"

    def test_stop_reports_alive_host_escalates_to_sigkill(self):
        d, host, child = self.stuck_host(self.KEY)
        self.assertEqual(termsess.stop(self.KEY, 2), "stopped")
        self.assertFalse(alive(host), "stop() said stopped while the host lives")
        self.assertTrue(wait_until(lambda: not alive(child), timeout=60))
        self.assertEqual(termsess.status(self.KEY, 2)["state"], "stopped")

    def test_stop_reports_alive_host_that_survives_as_error(self):
        d, host, _ = self.stuck_host(self.KEY, kill_wait=1.0)
        with self.unkillable(), self.assertRaisesRegex(termsess.TermError, str(host)):
            termsess.stop(self.KEY, 2)
        self.assertTrue(alive(host))
        self.assertEqual(termsess.read_state(d)["state"], "running")
        self.assertEqual(termsess.status(self.KEY, 2)["state"], "running")

    def test_stop_reports_alive_host_when_ps_cannot_tell(self):
        _, host, _ = self.stuck_host(self.KEY, kill_wait=1.0)
        with mock.patch.object(ptyhost, "proc_info", lambda *a: None), \
                mock.patch.object(proctree, "signal_pid") as sent, self.assertRaises(termsess.TermError):
            termsess.stop(self.KEY, 2)
        sent.assert_not_called()                          # nothing is signalled without an identity check
        self.assertTrue(alive(host))

    def test_stop_reports_alive_host_that_already_recorded_its_end(self):
        d, host, _ = self.stuck_host(self.KEY)
        ptyhost.write_json(str(d / "state.json"), dict(termsess.read_state(d), state="stopped"))
        self.assertEqual(termsess.stop(self.KEY, 2), "stopped")
        self.assertFalse(alive(host), "stop() said stopped while the host lives")

    @unittest.skipUnless(sys.platform.startswith("linux"), "/proc")
    def test_a_killed_host_is_gone_only_when_its_socket_is(self):
        """The kernel takes a killed process's command line about 1 ms before its sockets. A fast `ps` (few processes: a pid namespace) sees
        that moment; here /proc is read directly, which sees it in about half of the rounds."""
        code = "import socket, sys, time; s = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1]); s.listen(); print(1, flush=True); time.sleep(60)"

        def info(pid):
            try:
                with open(f"/proc/{pid}/cmdline", encoding="utf-8") as fh:
                    return "start", " ".join(fh.read().split("\0")).strip()
            except OSError:
                return None
        for n in range(30):
            path = str(self.tmp / f"{n}.sock")
            p = subprocess.Popen([sys.executable, "-I", "-S", "-c", code, path], stdout=subprocess.PIPE)
            self.addCleanup(lambda p=p: (p.kill(), p.wait(), p.stdout.close()))
            p.stdout.readline()
            self.assertIs(proctree.lives((p.pid, "start"), path, info), True)
            p.kill()
            while proctree.lives((p.pid, "start"), path, info) is not False:
                pass
            with socket.socket(socket.AF_UNIX) as s:
                self.assertRaises(ConnectionRefusedError, s.connect, path)

    def test_stop_reports_alive_host_never_kills_a_reused_pid(self):
        other = subprocess.Popen(["/bin/sleep", "60"])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        d = termsess.pane_dir(self.KEY, 2)
        ptyhost.write_json(str(d / "state.json"), {"state": "running", "host_pid": other.pid,
                                                   "host_start": "Thu Jan 1 00:00:00 1970"})
        self.assertEqual(termsess.stop(self.KEY, 2), "stopped")
        self.assertIsNone(other.poll())


class TestPsFails(TermBase):
    """A `ps` that fails or times out is unknown, never "gone" (the host here is busy: its socket refuses)."""

    def busy_host(self):
        self.assertEqual(termsess.start("k", str(self.repo), 2), "running")
        d = termsess.pane_dir("k", 2)
        st = termsess.read_state(d)
        for pid in (st["host_pid"], st["child_pid"]):
            self.addCleanup(proctree.signal_pid, pid, signal.SIGKILL)
        return d, st

    def broken_ps(self, error):
        real = subprocess.run

        def run(argv, *a, **k):
            if os.path.basename(argv[0]) == "ps":
                raise error
            return real(argv, *a, **k)
        return mock.patch.object(subprocess, "run", run)

    def test_host_alive_ps_fail_keeps_running_and_never_a_second_host(self):
        d, st = self.busy_host()
        for error in (OSError("no ps"), subprocess.TimeoutExpired("ps", 10)):
            with self.broken_ps(error), mock.patch.object(termsess, "connect", lambda *a, **k: None), \
                    mock.patch.object(termsess, "kill_leftovers") as killed, \
                    mock.patch.object(subprocess, "Popen") as spawned:
                self.assertIsNone(termsess.host_alive(st, d))
                self.assertEqual(termsess.status("k", 2)["state"], "running")
                self.assertEqual(termsess.start("k", str(self.repo), 2), "running")
            killed.assert_not_called()
            spawned.assert_not_called()
        self.assertTrue(alive(st["host_pid"]) and alive(st["child_pid"]))
        self.assertEqual(termsess.read_state(d)["host_pid"], st["host_pid"])

    def test_host_alive_ps_fail_with_no_such_pid_is_gone(self):
        gone = subprocess.Popen(["/usr/bin/true"])
        gone.wait()
        d = termsess.pane_dir("k", 2)
        st = {"state": "running", "host_pid": gone.pid}
        with self.broken_ps(OSError("no ps")):
            self.assertIs(termsess.host_alive(st, d), False)
            self.assertIs(termsess.host_alive(dict(st, host_pid=2 ** 80), d), False)

    def test_host_alive_ps_fail_trusts_no_host_for_orchestrator_commands(self):
        from ccbridge import orch_base
        self.busy_host()
        self.assertEqual(len(orch_base._known_pane_hosts()), 1)
        with self.broken_ps(OSError("no ps")):
            self.assertEqual(orch_base._known_pane_hosts(), {})


class TestLeftoversAndEnded(_Stuck, TermBase):
    """A failed `ps` never reads as "nothing left"; a recorded end counts only once the host process is gone."""

    def orphan(self):
        """The host died unrecorded, its child (ignores SIGHUP) lives."""
        code = "import signal,time\nfor s in (1, 15): signal.signal(s, signal.SIG_IGN)\nprint('up', flush=True)\ntime.sleep(600)"
        cmd = lambda repo, pane, **k: {"argv": [sys.executable, "-c", code], "cwd": repo, "env": dict(os.environ)}
        self.assertEqual(termsess.start("k", str(self.repo), 2, command=cmd), "running")
        d = termsess.pane_dir("k", 2)
        st = termsess.read_state(d)
        for pid in (st["host_pid"], st["child_pid"]):
            self.addCleanup(proctree.signal_pid, pid, signal.SIGKILL)
        s = termsess.connect(d)
        s.settimeout(10)
        got = b""
        while b"up" not in got:
            got += s.recv(4096)
        s.close()
        os.kill(st["host_pid"], signal.SIGKILL)
        self.assertTrue(wait_until(lambda: not alive(st["host_pid"]), timeout=60))
        self.assertTrue(alive(st["child_pid"]))
        return d, st

    def test_leftovers_ps_fail_neither_stopped_nor_a_second_session(self):
        d, st = self.orphan()
        with TestPsFails.broken_ps(self, OSError("no ps")), mock.patch.object(termsess, "KILL_WAIT", 0.3):
            with self.assertRaisesRegex(termsess.TermError, "ps"):
                termsess.stop("k", 2)
            with self.assertRaisesRegex(termsess.TermError, "ps"):
                termsess.start("k", str(self.repo), 2)
        self.assertEqual(termsess.read_state(d), st)              # the only record of tag and child stays
        self.assertTrue(alive(st["child_pid"]))

    def test_kill_identity_stop_kills_a_dead_hosts_leftovers(self):
        _, st = self.orphan()
        self.assertEqual(termsess.stop("k", 2), "stopped")
        self.assertTrue(wait_until(lambda: not alive(st["child_pid"]), timeout=60))

    def test_recorded_end_with_a_live_host_is_running_and_never_a_second_host(self):
        d, host, _ = self.stuck_host("k", kill_wait=1.0)
        ptyhost.write_json(str(d / "state.json"), dict(termsess.read_state(d), state="stopped"))
        os.unlink(termsess.sock_path(d))                          # what the host does next
        self.assertEqual(termsess.status("k", 2)["state"], "running")
        with mock.patch.object(termsess, "END_WAIT", 0.3), self.assertRaisesRegex(termsess.TermError, str(host)):
            termsess.start("k", str(self.repo), 2)
        self.assertEqual(termsess.read_state(d)["host_pid"], host)    # nothing new started
        with TestPsFails.broken_ps(self, OSError("no ps")):
            with self.assertRaises(termsess.TermError):
                termsess.stop("k", 2)
            self.assertEqual(termsess.status("k", 2)["state"], "running")


class TestDeadlineRetry(_Stuck, TermBase):
    def test_stop_deadline_retry_hanging_ps_gets_the_remaining_time(self):
        _, host, _ = self.stuck_host("k", kill_wait=1.0)
        real, limits = subprocess.run, []

        def run(argv, *a, **k):
            if os.path.basename(argv[0]) != "ps":
                return real(argv, *a, **k)
            limits.append(k["timeout"])
            time.sleep(k["timeout"])
            raise subprocess.TimeoutExpired("ps", k["timeout"])
        began = time.time()
        with mock.patch.object(proctree, "PS_FLOOR", 0.1), mock.patch.object(subprocess, "run", run), \
                self.assertRaises(termsess.TermError):
            termsess.stop("k", 2)
        self.assertLess(time.time() - began, 5)                   # waits 0.3 + 0.3 + 1.0; one fixed limit: 10 s
        self.assertTrue(limits and max(limits) <= 1.0, limits)
        self.assertTrue(alive(host))

    def test_stop_deadline_retry_one_failed_ps_at_the_escalation(self):
        real = proctree.kill_host
        for failing in ("identity", "snapshot"):
            _, host, _ = self.stuck_host("k")
            calls = []

            def kill_host(h, tail, info_of, child, tag, until=None):
                calls.append(1)
                if len(calls) > 1:
                    real(h, tail, info_of, child, tag, until)
                elif failing == "identity":
                    real(h, tail, lambda p: None, child, tag, until)
                else:
                    with mock.patch.object(proctree, "ps_table", lambda *a: None):
                        real(h, tail, info_of, child, tag, until)
            with mock.patch.object(proctree, "kill_host", kill_host):
                self.assertEqual(termsess.stop("k", 2), "stopped", failing)
            self.assertFalse(alive(host))


class TestKillIdentity(_Stuck, TermBase):
    def sleeper(self):
        p = subprocess.Popen(["/bin/sleep", "60"])
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def test_kill_identity_wrong_start_kills_nothing(self):
        p = self.sleeper()
        old = "Thu Jan 1 00:00:00 1970"
        self.assertEqual(proctree.kill_rooted([(p.pid, old), (p.pid, None), (None, None)]), [])
        self.assertIsNone(p.poll())
        start = proctree.ps_table()[p.pid][2]
        self.assertEqual([k[0] for k in proctree.kill_rooted([(p.pid, start)])], [p.pid])

    def test_kill_identity_another_command_is_not_the_host(self):
        p = self.sleeper()
        start = proctree.ps_table()[p.pid][2]
        proctree.kill_host((p.pid, start), "-m ccbridge.ptyhost /x", lambda pid: (start, "/bin/sleep 60"),
                           (None, None), None)
        with self.assertRaises(subprocess.TimeoutExpired):          # still running a second later
            p.wait(timeout=1)

    def test_kill_identity_escalation_names_host_child_and_tag(self):
        d, host, child = self.stuck_host("k")
        st = termsess.read_state(d)
        with mock.patch.object(proctree, "kill_rooted", wraps=proctree.kill_rooted) as killed:
            termsess.stop("k", 2)
        roots, tag = killed.call_args[0][:2]
        self.assertEqual(roots, [(host, st["host_start"]), (child, st["child_start"])])
        self.assertTrue(st["tag"] and tag == st["tag"])

    def test_kill_identity_sigterm_comes_before_sigkill(self):
        self.assertEqual(termsess.start("k", str(self.repo), 2), "running")
        host = termsess.read_state(termsess.pane_dir("k", 2))["host_pid"]
        self.addCleanup(proctree.signal_pid, host, signal.SIGKILL)
        with mock.patch.object(ptyhost, "send_msg"), mock.patch.object(termsess, "STOP_WAIT", 0.3), \
                mock.patch.object(proctree, "kill_rooted") as killed:      # the host never gets b"k"
            self.assertEqual(termsess.stop("k", 2), "stopped")
        killed.assert_not_called()
        self.assertFalse(alive(host))

    def test_kill_identity_no_signal_to_a_host_still_exiting(self):
        d = termsess.pane_dir("k", 2)
        ptyhost.write_json(str(d / "state.json"), {"state": "stopped", "host_pid": 99999})
        sock = mock.Mock(**{"recv.return_value": b""})             # closed, the process follows a little later
        looks = iter([True, True, True])
        with mock.patch.object(termsess, "connect", side_effect=[sock, None]), \
                mock.patch.object(termsess, "_lives", lambda *a: next(looks, False)), \
                mock.patch.object(proctree, "signal_pid") as sent:
            self.assertEqual(termsess.stop("k", 2), "stopped")
        sent.assert_not_called()


class TestStopApi(_Stuck, ServerBase):
    def state(self):
        st, _, body = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())
        self.assertEqual(st, 200, body)
        return {p["pane"]: p["state"] for p in json.loads(body)["panes"]}[2]

    def test_stop_api_truth_host_survives(self):
        _, host, _ = self.stuck_host(self.key, kill_wait=1.0)
        self.post("/api/term/start", {"repo": self.key, "pane": 1})      # pane 2 is not the last Claude pane
        with self.unkillable():
            st, doc = self.post("/api/term/stop", {"repo": self.key, "pane": 2})
            self.assertEqual(st, 500, doc)
            self.assertIn("still", doc["error"])
            self.assertEqual(self.state(), "running")
            st, doc = self.post("/api/term/close", {"repo": self.key, "pane": 2})
            self.assertEqual(st, 500, doc)
            self.assertEqual(self.state(), "running")          # not forgotten
        self.assertTrue(alive(host))

    def test_stop_api_truth_stopped_means_gone(self):
        _, host, _ = self.stuck_host(self.key)
        self.assertEqual(self.post("/api/term/stop", {"repo": self.key, "pane": 2}),
                         (200, {"pane": 2, "state": "stopped"}))
        self.assertFalse(alive(host), "the API said stopped while the host lives")
        self.assertEqual(self.state(), "stopped")


def ps_failing(with_e):
    """`subprocess.run` where `ps -E` (with_e) or the plain `ps` fails; everything else runs. On Linux, whose tags are
    in /proc: no environment can be looked at."""
    if with_e and proctree._linux():
        return mock.patch.object(procenv, "environs", side_effect=dict.fromkeys)
    real = subprocess.run

    def run(cmd, *a, **k):
        if os.path.basename(cmd[0]) == "ps" and "-A" in cmd and ("-E" in cmd) is with_e:
            raise subprocess.TimeoutExpired(cmd, 1)
        return real(cmd, *a, **k)
    return mock.patch.object(subprocess, "run", run)


class TestTaglessPs(TermBase):
    def orphan(self, tag):
        """A tagged process no recorded child leads to (python: its environment is visible to `ps -E`)."""
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                             env=proctree.tagged_env(os.environ, tag))
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def test_tagless_ps_is_could_not_look(self):
        for with_e in (True, False):
            tag = proctree.new_tag()
            p = self.orphan(tag)
            with ps_failing(with_e):
                self.assertFalse(proctree.kill_orphans(None, None, tag), with_e)
            self.assertIsNone(p.poll())
            self.assertTrue(proctree.kill_orphans(None, None, tag))
            self.assertEqual(p.wait(timeout=60), -signal.SIGKILL)

    def test_tagless_ps_still_kills_the_recorded_child(self):
        p = self.orphan(proctree.new_tag())
        start = proctree.ps_table()[p.pid][2]
        with ps_failing(True):
            self.assertFalse(proctree.kill_orphans(p.pid, start, proctree.new_tag()))
        self.assertEqual(p.wait(timeout=60), -signal.SIGKILL)

    def test_tagless_ps_without_a_tag_has_looked(self):
        with ps_failing(True):
            self.assertTrue(proctree.kill_orphans(2 ** 30, "Thu Jan 1 00:00:00 1970", None))

    def test_tagless_ps_stop_and_start_do_not_trust_it(self):
        tag = proctree.new_tag()
        p = self.orphan(tag)
        d = termsess.pane_dir("k", 2)
        d.mkdir(parents=True, exist_ok=True)
        ptyhost.write_json(str(d / "state.json"), {"state": "running", "tag": tag, "repo": str(self.repo)})
        with ps_failing(True):
            with self.assertRaises(termsess.TermError):
                termsess.stop("k", 2)
            with self.assertRaises(termsess.TermError):
                termsess.start("k", str(self.repo), 2)
        self.assertEqual(termsess.read_state(d)["state"], "running")
        self.assertIsNone(p.poll())
        self.assertEqual(termsess.stop("k", 2), "stopped")
        self.assertEqual(p.wait(timeout=60), -signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()

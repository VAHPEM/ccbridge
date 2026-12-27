# -*- coding: utf-8 -*-
"""The Terminal tab's PTY host (`ccbridge.ptyhost`) and session manager (`ccbridge.termsess`): real hosts on a
temporary home, harmless children (`/bin/cat`, `sh -c`), never `claude`."""
import json
import os
import stat
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from term_helpers import ROOT, TermBase, alive, sh, wait_until

from ccbridge import ptyhost, termsess


class Reader:
    """Reads a host connection: output bytes and the exit message."""

    def __init__(self, sock):
        self.s, self.rd, self.out, self.exit = sock, ptyhost.MsgReader(), b"", None
        self.s.settimeout(10)

    def until(self, pred, timeout=10):
        end = time.time() + timeout
        while not pred(self) and time.time() < end and self.exit is None:
            data = self.s.recv(65536)
            if not data:
                break
            for kind, payload in self.rd.feed(data):
                if kind == b"o":
                    self.out += payload
                elif kind == b"x":
                    self.exit = json.loads(payload)
        return self

    def send(self, kind, payload=b""):
        ptyhost.send_msg(self.s, kind, payload)


class TestPtyHost(TermBase):
    def start(self, pane=0, **kw):
        return termsess.start("repo", str(self.repo), pane, **kw)

    def attach(self, pane=0):
        s = termsess.attach("repo", pane)
        self.assertIsNotNone(s)
        self.addCleanup(s.close)
        return Reader(s)

    def test_output_and_replay_on_reattach(self):
        self.assertEqual(self.start(), "running")
        r = self.attach()
        r.send(b"i", b"hello-pty\n")
        r.until(lambda x: x.out.count(b"hello-pty") >= 2)     # the echo and cat's copy
        self.assertGreaterEqual(r.out.count(b"hello-pty"), 2, r.out)
        r.s.close()
        r2 = self.attach()                                      # a new client: the replay first
        r2.until(lambda x: x.out.count(b"hello-pty") >= 2, timeout=60)
        self.assertGreaterEqual(r2.out.count(b"hello-pty"), 2, r2.out)
        self.assertEqual(termsess.status("repo", 0)["state"], "running")

    def test_several_clients_all_receive_output(self):
        self.start()
        a, b = self.attach(), self.attach()
        b.send(b"i", b"from-b\n")
        a.until(lambda x: b"from-b" in x.out)
        b.until(lambda x: b"from-b" in x.out)
        self.assertIn(b"from-b", a.out)
        self.assertIn(b"from-b", b.out)

    def test_resize_visible_to_child(self):
        termsess.pane_command = sh("stty size; while read l; do stty size; done")
        self.start(cols=90, rows=31)
        r = self.attach()
        r.until(lambda x: b"31 90" in x.out)
        self.assertIn(b"31 90", r.out)                          # the size is set before the child runs
        r.send(b"r", json.dumps({"cols": 132, "rows": 43}).encode())
        r.send(b"i", b"\n")
        r.until(lambda x: b"43 132" in x.out)
        self.assertIn(b"43 132", r.out)

    def test_sigwinch_reaches_the_foreground_child(self):
        termsess.pane_command = sh("trap 'stty size' WINCH; echo ready; while :; do sleep 0.05; done")
        self.start()
        r = self.attach()
        r.until(lambda x: b"ready" in x.out)
        r.send(b"r", json.dumps({"cols": 101, "rows": 33}).encode())
        r.until(lambda x: b"33 101" in x.out)
        self.assertIn(b"33 101", r.out)

    def test_exit_code_reported(self):
        termsess.pane_command = sh("read x; echo bye; exit 7")
        self.start()
        r = self.attach()
        r.send(b"i", b"go\n")
        r.until(lambda x: False)
        self.assertEqual(r.exit, {"code": 7, "state": "exited"})
        self.assertIn(b"bye", r.out)
        # b"x" is sent before the host closes and exits; while it lives, status says running (a pane ends only
        # once its host is gone), so wait for that, bounded, then check the recorded end
        wait_until(lambda: termsess.status("repo", 0)["state"] != "running")
        st = termsess.status("repo", 0)
        self.assertEqual((st["state"], st["exit_code"]), ("exited", 7))
        self.assertIn(b"bye", termsess.replay("repo", 0))

    def test_last_output_before_exit_delivered(self):
        termsess.pane_command = sh("i=0; while [ $i -lt 2000 ]; do echo line-$i; i=$((i+1)); done; exit 0")
        self.start()
        wait_until(lambda: termsess.status("repo", 0)["state"] == "exited")
        self.assertIn(b"line-1999", termsess.replay("repo", 0))
        self.assertEqual(termsess.status("repo", 0)["exit_code"], 0)

    def test_replay_ring_capped_at_256k(self):
        termsess.pane_command = sh("head -c 400000 /dev/zero | tr '\\0' a; echo; echo END-MARK; exec cat")
        self.start()
        r = self.attach()
        r.until(lambda x: b"END-MARK" in x.out)
        time.sleep(0.2)
        r2 = self.attach()
        r2.until(lambda x: b"END-MARK" in x.out)
        self.assertLessEqual(len(r2.out), ptyhost.RING)
        self.assertGreater(len(r2.out), ptyhost.RING - 1024)
        self.assertTrue(r2.out.rstrip().endswith(b"END-MARK"))

    def test_stop_kills_grandchild(self):
        termsess.pane_command = sh("sleep 300 & echo $! > gc.pid; echo started; sleep 300")
        self.start()
        pidf = self.repo / "gc.pid"
        self.assertTrue(wait_until(lambda: pidf.exists() and pidf.read_text().strip()))
        gc = int(pidf.read_text())
        child = termsess.read_state(termsess.pane_dir("repo", 0))["child_pid"]
        self.assertTrue(alive(gc) and alive(child))
        self.assertEqual(termsess.stop("repo", 0), "stopped")
        self.assertTrue(wait_until(lambda: not alive(gc) and not alive(child), timeout=60))
        self.assertTrue(wait_until(lambda: termsess.status("repo", 0)["state"] != "running", timeout=10))
        st = termsess.status("repo", 0)
        self.assertEqual(st["state"], "stopped")
        self.assertIsInstance(st["exit_code"], int)

    def test_stop_flood_child_exits_promptly_with_exit_code(self):
        """A killed child whose output fills the PTY stays stuck in exit (macOS state `Es`) until the master is
        drained: stop must keep draining while it reaps, so it ends fast and records the exit code."""
        termsess.pane_command = sh("echo flooding; exec yes flood-flood-flood-flood")
        self.start()
        d = termsess.pane_dir("repo", 0)
        r = self.attach()
        r.until(lambda x: x.out.count(b"flood-flood") > 100)
        time.sleep(0.3)
        child = termsess.read_state(d)["child_pid"]
        t0 = time.time()
        self.assertEqual(termsess.stop("repo", 0), "stopped")
        took = time.time() - t0
        self.assertTrue(wait_until(lambda: termsess.status("repo", 0)["state"] != "running", timeout=10))
        st = termsess.status("repo", 0)
        self.assertEqual(st["state"], "stopped")
        # The discriminator is the exit code, an event, not a wall clock: without draining, ptyhost.reap(block=True)
        # gives up at its own 5 s deadline with the child unreaped, so exit_code stays None. An int here means the
        # child was reaped before that deadline, however loaded the machine is (the fixed path took 0.7-3 s alone,
        # 3.35 s and 5.5 s on whole-suite runs at load averages around 40, so no wall bound near 5 s separates the
        # two). The wall bound left only catches a hang: stop's own limit, termsess.STOP_WAIT.
        self.assertIsInstance(st["exit_code"], int, st)
        self.assertLess(took, termsess.STOP_WAIT)
        self.assertTrue(wait_until(lambda: not alive(child), timeout=60))

    def test_stop_kills_double_forked_descendant(self):
        """A descendant re-parented to launchd (its parent exited) is found by the kill tag in its environment."""
        termsess.pane_command = lambda p, n, fresh=False: {
            "argv": ["/bin/sh", "-c", f"( {sys.executable} -c 'import os,time; open(\"gc.pid\",\"w\").write(str(os.getpid())); time.sleep(300)' & ); exec cat"],
            "cwd": p, "env": {"PATH": "/usr/bin:/bin"}}
        self.start()
        pidf = self.repo / "gc.pid"
        self.assertTrue(wait_until(lambda: pidf.exists() and pidf.read_text().strip()))
        gc = int(pidf.read_text())
        self.assertTrue(alive(gc))
        termsess.stop("repo", 0)
        self.assertTrue(wait_until(lambda: not alive(gc), timeout=60))

    def test_start_idempotent_and_fresh_passed(self):
        seen = []

        def cmd(p, n, fresh=False):
            seen.append(fresh)
            return sh("echo fresh=$FRESH; exec cat")(p, n, fresh=fresh)
        termsess.pane_command = cmd
        self.start(pane=2, fresh=True)
        pid = termsess.read_state(termsess.pane_dir("repo", 2))["host_pid"]
        self.assertEqual(self.start(pane=2, fresh=False), "running")
        self.assertEqual(termsess.read_state(termsess.pane_dir("repo", 2))["host_pid"], pid)
        self.assertEqual(seen, [True])                          # the running pane was left alone
        r = self.attach(2)
        r.until(lambda x: b"fresh=1" in x.out)
        self.assertIn(b"fresh=1", r.out)

    def test_host_detached_and_modes(self):
        self.start()
        d = termsess.pane_dir("repo", 0)
        st = termsess.read_state(d)
        host = st["host_pid"]
        ps = subprocess.run(["ps", "-o", "ppid=,sess=,pgid=", "-p", str(host)], capture_output=True, text=True)
        ppid = int(ps.stdout.split()[0])
        self.assertNotEqual(ppid, os.getpid())                   # re-parented: never the server's zombie
        self.assertNotEqual(os.getpgid(host), os.getpgid(0))
        self.assertEqual(stat.S_IMODE(os.stat(d.parent).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(d / "s").st_mode), 0o600)
        self.assertFalse((d / "spec.json").exists())             # the child's environment is not left on disk
        self.assertLess(len(str(d / "s").encode()), 104)
        fds = subprocess.run(["lsof", "-p", str(host), "-Fn"], capture_output=True, text=True).stdout
        self.assertNotIn("pipe", fds.lower().replace("pipes", ""), "no inherited pipes")

    def test_socket_path_too_long_refused(self):
        with mock.patch.object(termsess.config, "home", lambda: Path("/tmp") / ("x" * 90)):
            with self.assertRaises(termsess.TermError):
                termsess.sock_path(termsess.Path("/tmp") / ("x" * 90) / "term" / "0123456789abcdef")

    def test_host_survives_server_restart_and_reattached(self):
        """A 'server' process starts the pane and exits; this process (the restarted server) finds the host."""
        code = ("import sys; sys.path.insert(0, %r); from ccbridge import termsess\n"
                "termsess.start('repo', %r, 1, command=lambda p, n, fresh=False: {'argv': ['/bin/cat'], "
                "'cwd': p, 'env': {'PATH': '/usr/bin:/bin'}})\n"
                "s = termsess.attach('repo', 1); from ccbridge import ptyhost; ptyhost.send_msg(s, b'i', b'before\\n')\n"
                "import time; time.sleep(0.5)\n") % (str(ROOT), str(self.repo))
        subprocess.run([sys.executable, "-c", code], check=True, timeout=30, env=dict(os.environ))
        self.assertEqual(termsess.status("repo", 1)["state"], "running")
        r = self.attach(1)
        r.until(lambda x: b"before" in x.out)
        self.assertIn(b"before", r.out)                          # replay from before the restart
        r.send(b"i", b"after\n")
        r.until(lambda x: x.out.count(b"after") >= 2)
        self.assertGreaterEqual(r.out.count(b"after"), 2)

    def test_dead_host_reads_exited(self):
        ready = self.tmp / "ready"
        termsess.pane_command = sh(f"trap '' HUP; touch '{ready}'; sleep 300; :")      # outlives its PTY's master
        self.start(pane=3)
        self.assertTrue(wait_until(ready.exists, timeout=20))       # before its trap, the host's end would end it too
        d = termsess.pane_dir("repo", 3)
        st = termsess.read_state(d)
        os.kill(st["host_pid"], 9)
        self.assertTrue(wait_until(lambda: termsess.status("repo", 3)["state"] == "exited", timeout=60))
        self.assertIsNone(termsess.status("repo", 3)["exit_code"])
        self.assertTrue(alive(st["child_pid"]))
        termsess.stop("repo", 3)                                 # kills what the dead host left (tag)
        self.assertTrue(wait_until(lambda: not alive(st["child_pid"]), timeout=60))
        self.assertEqual(termsess.status("repo", 3)["state"], "stopped")

    def test_busy_host_refusing_connections_still_running(self):
        # a host ending (kill_tree's ps calls) or under load with a full backlog refuses connect() before it
        # records its end: that must read "running" (not "exited", code null), never get a second host, and stop
        termsess.pane_command = sh("sleep 300")
        self.start(pane=2)
        d = termsess.pane_dir("repo", 2)
        st = termsess.read_state(d)
        sock = termsess.sock_path(d)
        os.rename(sock, str(d / "away"))                         # connect() now fails, the host lives on
        self.assertEqual(termsess.status("repo", 2)["state"], "running")
        self.assertEqual(self.start(pane=2), "running")
        self.assertEqual(termsess.read_state(d)["host_pid"], st["host_pid"])     # no second host
        termsess.stop("repo", 2)
        self.assertTrue(wait_until(lambda: not alive(st["host_pid"]) and not alive(st["child_pid"]), timeout=10))
        self.assertEqual(termsess.status("repo", 2)["state"], "stopped")

    def test_never_started_pane_is_stopped(self):
        self.assertEqual(termsess.status("repo", 1), {"pane": 1, "kind": "claude", "state": "stopped",
                                                       "exit_code": None})
        self.assertEqual(termsess.status("repo", 0)["kind"], "shell")


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""`task finish` restarts the run board after a merge or a checkout-mode commit in ccbridge's own checkout when the running server's code
is not the checkout's (`orch_finish.restart_board` -> `ledgerio.ensure_server`). The task repo stands in for the
checkout (`graphserver.PKG` patched); every server runs on a temporary port with a temporary CCBRIDGE_HOME."""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from term_helpers import ROOT, alive, stop_all_hosts, wait_until  # noqa: E402
from test_graph_host import PatientClock, direct  # noqa: E402
from test_graph_restart import OLD_SERVER  # noqa: E402
from test_tasks import TaskBase, git  # noqa: E402

from ccbridge import (boardproof, boardserver, config, graphserver, ledgerio, orch_finish, orchestrator,  # noqa: E402
                      ptyhost, termsess)

# A pane host as the old board server starts one: from a child of the server, through `termsess.start`.
START_PANE = '''
import sys
from ccbridge import termsess
termsess.start("k", sys.argv[1], 1, command=lambda repo, pane, **kw: {
    "argv": ["/bin/cat"], "cwd": repo, "env": {"PATH": "/usr/bin:/bin", "TERM": "xterm"}})
'''
SPAWN_PANE = f'''
import os, subprocess, sys
subprocess.run([sys.executable, "-c", {START_PANE!r}, os.environ["PANE_REPO"]], check=True,
               cwd={str(ROOT)!r}, env=dict(os.environ, PYTHONPATH={str(ROOT)!r}))
'''


class TestFinishRestartsBoard(TaskBase):
    def setUp(self):
        super().setUp()
        self.home = Path(self.env["CCBRIDGE_HOME"])
        p = mock.patch.dict(os.environ, self.env)
        p.start()
        self.addCleanup(p.stop)
        for target, name, kw in ((orch_finish, "refuse_inside_worker", {}),      # the suite may run in a worker
                                 (orch_finish, "notify", {}),
                                 (graphserver, "PKG", {"new": self.repo / "ccbridge"})):
            q = mock.patch.object(target, name, **kw)
            q.start()
            self.addCleanup(q.stop)
        self.cfg = config.load()
        self.port = int(self.cfg["graph_port"])
        self.assertNotEqual(self.port, 8765)
        self.url = f"http://127.0.0.1:{self.port}"

    def reviewed(self):
        t, _ = self.new_task(None, None, "--worktree", "yes")
        self.tick()
        self.assertEqual(t.status(), "review")
        return t

    def stop_board(self):
        """Stop the board server this test's home names (graph-server.pid), if one answers on the test port."""
        pidfile = self.home / "graph-server.pid"
        pid = graphserver.own_server(pidfile, self.port)
        if pid:
            os.kill(pid, signal.SIGTERM)
            self.assertTrue(wait_until(lambda: ledgerio._answers(self.url + "/") is None, 30))

    def finish(self, t, probe=(True, "0" * 16), ensure=None, **kw):
        """finish_task with the board's answer and `ensure_server` faked. -> (output lines, the ensure mock)."""
        ensure = ensure or mock.Mock(return_value=(self.url, "replaced it; started"))
        with mock.patch.object(ledgerio, "_probe", return_value=probe), \
                mock.patch.object(ledgerio, "ensure_server", ensure):
            return orchestrator.finish_task(t, self.cfg, **kw), ensure

    def test_finish_restarts_board_after_a_fast_forward(self):
        out, ensure = self.finish(self.reviewed())
        self.assertIn("fast-forwarded", "\n".join(out))
        ensure.assert_called_once_with(self.cfg)
        self.assertIn(f"run board {self.url}: replaced it; started", out)

    def test_finish_restarts_board_after_a_merge_commit(self):
        t = self.reviewed()
        (self.repo / "other.txt").write_text("x\n")
        git("add", "other.txt", cwd=self.repo)
        git("commit", "-q", "-m", "other", cwd=self.repo)
        out, ensure = self.finish(t, probe=(True, None))      # a server older than the code header
        self.assertIn("(merge commit)", "\n".join(out))
        ensure.assert_called_once_with(self.cfg)

    def test_finish_restarts_board_checkout(self):
        """Checkout mode (no worktree): the finish commit lands in the checkout itself."""
        t, _ = self.new_task(None, None, "--worktree", "no")
        self.tick()
        self.assertEqual(t.status(), "review")
        out, ensure = self.finish(t)
        self.assertRegex("\n".join(out), r"(?m)^committed [0-9a-f]{10}$")
        ensure.assert_called_once_with(self.cfg)
        self.assertIn(f"run board {self.url}: replaced it; started", out)

    def test_finish_restarts_board_not_without_a_merge(self):
        out, ensure = self.finish(self.reviewed(), commit=False)
        ensure.assert_not_called()
        self.assertNotIn("run board", "\n".join(out))

    def test_finish_restarts_board_only_when_it_runs_other_code(self):
        ensure = mock.Mock()
        for probe in ((True, graphserver.fingerprint()), (None, None), (False, None)):   # current, none, foreign
            with mock.patch.object(ledgerio, "_probe", return_value=probe), \
                    mock.patch.object(ledgerio, "ensure_server", ensure):
                self.assertEqual(orch_finish.restart_board(self.cfg, str(self.repo)), [], probe)
        ensure.assert_not_called()

    def test_finish_restarts_board_asks_the_socket_and_else_the_port(self):
        ensure = mock.Mock(return_value=(self.url, "replaced it; started"))
        with mock.patch.object(ledgerio, "ensure_server", ensure), \
                mock.patch.object(boardserver, "_ask_port", return_value=(True, "0" * 16)) as port, \
                mock.patch.object(boardserver.boardsock, "state") as state:
            state.return_value = {"pid": 1, "code": graphserver.fingerprint()}
            self.assertEqual(orch_finish.restart_board(self.cfg, str(self.repo)), [])
            state.return_value = {"pid": 1, "code": "0" * 16}
            self.assertTrue(orch_finish.restart_board(self.cfg, str(self.repo)))
            port.assert_not_called()
            state.return_value = None                             # a board from before the socket
            self.assertTrue(orch_finish.restart_board(self.cfg, str(self.repo)))
            port.assert_called_once()
        self.assertEqual(ensure.call_count, 2)

    def test_finish_restarts_board_not_for_another_repo(self):
        with mock.patch.object(graphserver, "PKG", self.tmp / "elsewhere" / "ccbridge"):
            (self.tmp / "elsewhere").mkdir()
            out, ensure = self.finish(self.reviewed())
        ensure.assert_not_called()
        self.assertIn("fast-forwarded", "\n".join(out))

    def test_finish_restarts_board_failure_never_fails_the_finish(self):
        t = self.reviewed()
        out, _ = self.finish(t, ensure=mock.Mock(side_effect=OSError("no fork\nleft")))
        self.assertIn("run board not restarted: no fork left. Run `ccbridge serve`", out)
        self.assertEqual(t.status(), "done")
        self.assertIn("run board not restarted", Path(t.p("progress.md")).read_text())

    def test_finish_restarts_board_for_real_and_panes_survive(self):
        """A real stale server on a temporary port, a pane host started from it: the finish replaces the server and
        the host, its child and its socket are the same afterwards."""
        t = self.reviewed()
        short = Path(tempfile.mkdtemp(prefix="ccbf", dir="/tmp"))     # the host's socket path: < 104 bytes
        self.addCleanup(shutil.rmtree, short, True)
        pkg = short / "old" / "ccbridge"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("")
        (pkg / "graphserver.py").write_text(SPAWN_PANE + OLD_SERVER)
        runs = Path(config.expand(self.cfg["beacon_runs"]))
        runs.mkdir(parents=True, exist_ok=True)
        env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(short / "h")})
        self.stop_board()                    # creating the task started one on this port
        old = subprocess.Popen([sys.executable, "-m", "ccbridge.graphserver", str(self.port), str(runs)],
                               cwd=str(short / "old"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               env=dict(os.environ, PYTHONPATH=str(short / "old"), PANE_REPO=str(self.repo),
                                        CCBRIDGE_HOME=str(short / "h")), start_new_session=True)
        self.addCleanup(lambda: (old.kill(), old.wait()))
        self.addCleanup(stop_all_hosts, short / "h")
        self.assertTrue(wait_until(lambda: ledgerio._answers(self.url + "/"), 30))
        with env:
            d = termsess.pane_dir("k", 1)
        before = termsess.read_state(d)
        self.assertTrue(termsess.host_alive(before, d), before)
        host, child = before["host_pid"], before["child_pid"]
        self.assertNotEqual(os.getpgid(host), os.getpgid(old.pid))     # detached from the server
        (self.home / "graph-server.pid").write_text(f"{old.pid}\n")

        self.addCleanup(self.stop_board)       # the replacement
        with mock.patch.object(graphserver, "main_checkout", return_value=True), \
                mock.patch.object(boardserver, "time", PatientClock(self.url + "/")):
            out = orchestrator.finish_task(t, self.cfg)
        self.assertIn(f"run board {self.url}: replaced the graph server running other code (pid {old.pid}); started",
                      [direct(x) for x in out])
        old.wait(timeout=10)
        boardproof.host(self.port, wait=0)     # graph-server.pid names the replacement: it gets the login
        self.assertEqual(ledgerio._probe(self.url + "/"), (True, graphserver.fingerprint()))
        self.assertTrue(termsess.host_alive(termsess.read_state(d), d))
        self.assertTrue(alive(host) and alive(child))
        s = termsess.connect(d)                                       # the socket still answers: /bin/cat echoes
        self.assertIsNotNone(s)
        with s:
            s.settimeout(10)
            ptyhost.send_msg(s, b"i", b"still-here\n")
            seen = b""
            while b"still-here" not in seen:
                got = s.recv(65536)
                self.assertTrue(got, "the pane host closed the connection")
                seen += got


if __name__ == "__main__":
    unittest.main()

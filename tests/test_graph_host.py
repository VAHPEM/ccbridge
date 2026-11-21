# -*- coding: utf-8 -*-
"""C3: the local graph server (ccbridge.graphserver, started by ledgerio.ensure_server) answers only requests
whose Host header names it (127.0.0.1 / localhost / [::1] with its port): a foreign Host (DNS rebinding) or none
gets 403. ensure_server replaces an older ccbridge's plain http.server and leaves a foreign program alone."""
import http.client
import os
import signal
import socket
import subprocess
import sys
import tempfile
import shutil
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ccbridge import ledgerio  # noqa: E402


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class GraphBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccbridge-graph-"))
        self.home = self.tmp / "home"
        self.runs = self.tmp / "runs"
        (self.runs / "r1").mkdir(parents=True)
        (self.runs / "r1" / "graph.html").write_text("<html>graph</html>")
        self.port = free_port()
        self.cfg = {"beacon_runs": str(self.runs), "graph_port": self.port}
        self.patch = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)})
        self.patch.start()
        self.pids = []

    def tearDown(self):
        pidf = self.home / "graph-server.pid"
        if pidf.exists():
            self.pids.append(int(pidf.read_text().split()[0]))
        for pid in self.pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def get(self, host, path="/r1/graph.html"):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            c.putrequest("GET", path, skip_host=True)
            if host is not None:
                c.putheader("Host", host)
            c.endheaders()
            r = c.getresponse()
            return r.status, r.read(), r.getheader("X-Ccbridge-Graph")
        finally:
            c.close()


class TestGraphHost(GraphBase):
    def test_graph_host_allowed_hosts_200(self):
        url, what = ledgerio.ensure_server(self.cfg)
        self.assertEqual(what, "started")
        for host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}", f"LOCALHOST:{self.port}",
                     f"[::1]:{self.port}"):
            st, body, mark = self.get(host)
            self.assertEqual(st, 200, host)
            self.assertIn(b"graph", body)
            self.assertEqual(mark, "1")
        self.assertEqual(ledgerio.ensure_server(self.cfg)[1], "already running")

    def test_graph_host_foreign_host_403(self):
        ledgerio.ensure_server(self.cfg)
        for host in (f"evil.example:{self.port}", "evil.example", "127.0.0.1", f"127.0.0.1:{self.port + 1}",
                     f"localhost.evil.example:{self.port}", f"127.0.0.1:{self.port}.evil"):
            st, body, _ = self.get(host)
            self.assertEqual(st, 403, host)
            self.assertNotIn(b"graph", body)
        st, _, _ = self.get("evil.example", path="/")       # no directory listing either
        self.assertEqual(st, 403)

    def test_graph_host_missing_host_403(self):
        ledgerio.ensure_server(self.cfg)
        st, body, _ = self.get(None)
        self.assertEqual(st, 403)
        self.assertNotIn(b"graph", body)

    def test_graph_host_head_checked_too(self):
        ledgerio.ensure_server(self.cfg)
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.putrequest("HEAD", "/r1/graph.html", skip_host=True)
        c.putheader("Host", "evil.example")
        c.endheaders()
        self.assertEqual(c.getresponse().status, 403)
        c.close()

    def test_graph_host_old_server_replaced(self):
        old = subprocess.Popen([sys.executable, "-m", "http.server", str(self.port), "--bind", "127.0.0.1",
                                "--directory", str(self.runs)], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True)
        self.pids.append(old.pid)
        self.home.mkdir(parents=True)
        (self.home / "graph-server.pid").write_text(f"{old.pid}\n")
        for _ in range(50):
            if ledgerio._answers(f"http://127.0.0.1:{self.port}/") is not None:
                break
            time.sleep(0.1)
        self.assertIs(ledgerio._answers(f"http://127.0.0.1:{self.port}/"), False)
        _, what = ledgerio.ensure_server(self.cfg)
        self.assertIn(f"replaced the old server without a Host check (pid {old.pid})", what)
        old.wait(timeout=5)
        self.assertEqual(self.get("evil.example")[0], 403)

    def test_graph_host_foreign_program_left_alone(self):
        other = subprocess.Popen([sys.executable, "-m", "http.server", str(self.port), "--bind", "127.0.0.1",
                                  "--directory", str(self.runs)], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
        self.pids.append(other.pid)
        for _ in range(50):
            if ledgerio._answers(f"http://127.0.0.1:{self.port}/") is not None:
                break
            time.sleep(0.1)
        _, what = ledgerio.ensure_server(self.cfg)      # no pid file: not ccbridge's
        self.assertIn("taken by another program", what)
        self.assertIsNone(other.poll())

    def test_graph_host_old_server_not_ours_to_stop(self):
        other = subprocess.Popen([sys.executable, "-m", "http.server", str(self.port), "--bind", "127.0.0.1",
                                  "--directory", str(self.runs)], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
        self.pids.append(other.pid)
        for _ in range(50):
            if ledgerio._answers(f"http://127.0.0.1:{self.port}/") is not None:
                break
            time.sleep(0.1)
        with mock.patch.object(ledgerio, "_old_server", return_value=4242), \
                mock.patch.object(ledgerio.os, "kill", side_effect=PermissionError("not permitted")):
            _, what = ledgerio.ensure_server(self.cfg)      # no traceback: reported, nothing started
        self.assertIn("could not be stopped", what)
        self.assertIsNone(other.poll())
        self.assertFalse((self.home / "graph-server.pid").exists())


if __name__ == "__main__":
    unittest.main()

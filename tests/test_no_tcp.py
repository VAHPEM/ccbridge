# -*- coding: utf-8 -*-
"""The board has no network port any more (docs/design/APP-ONLY.md, section 8): no file of ccbridge names one but for the short
list below, each with its reason, and a started board listens on its private socket alone."""
import json
import os
import re
import signal
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import tmp_owner  # noqa: E402
from term_helpers import wait_until  # noqa: E402

from ccbridge import boardsock, proctree  # noqa: E402

PKG = ROOT / "ccbridge"
NAMES = re.compile(r"\bAF_INET6?\b|\w*HTTPServer\(\(|\bTCPServer\b|\b8765\b|\bcreate_server\(|\bThreadingHTTPServer\b")
# (file, what it names): why
ALLOWED = {
    ("otlp.py", "ThreadingHTTPServer"): "the relay that takes a job's own telemetry: a job's process, never the board's",
    ("otlp.py", "TCPServer"): "the same relay",
    ("graphserver.py", "ThreadingHTTPServer"): "the board's own class: `address_family` is AF_UNIX, nothing is bound by it",
    ("reqbg_bwrap.py", "AF_INET"): "a comment: the socket families that a sandboxed run may use",
    ("reqbg_bwrap.py", "AF_INET6"): "the same comment",
    ("real_seal.py", "AF_INET"): "a try whether the socket filter refuses it: a socket is made and closed, never bound",
    ("real_seal.py", "AF_INET6"): "the same try",
}
OPEN = re.compile(r"/(?:tcp|udp|udplite|raw|dccp|sctp)6?$")


def named():
    """{(file, name)} of the package's own files; not the xterm.js of others."""
    out = set()
    for p in sorted(PKG.rglob("*")):
        if p.suffix in (".py", ".js", ".html", ".css", ".md", ".json", ".sh") and "vendor" not in p.parts:
            out |= {(p.relative_to(PKG).as_posix(), m) for m in NAMES.findall(p.read_text(encoding="utf-8"))}
    return out


def inodes(pid):
    """The inodes of the sockets that process `pid` holds."""
    out = set()
    for fd in os.listdir(f"/proc/{pid}/fd"):
        try:
            out |= set(re.findall(r"^socket:\[(\d+)\]$", os.readlink(f"/proc/{pid}/fd/{fd}")))
        except FileNotFoundError:                  # closed since the listing
            pass
    return out


def network_rows(pid):
    """The rows of `pid`'s sockets in /proc/net/tcp, tcp6, udp, udp6, ..., as "tcp 0100007F:223D"."""
    mine, out = inodes(pid), []
    for f in sorted(Path(f"/proc/{pid}/net").iterdir()):
        if OPEN.search(str(f)):
            rows = [r.split() for r in f.read_text().splitlines()[1:]]
            out += [f"{f.name} {r[1]}" for r in rows if len(r) > 9 and r[9] in mine]
    return out


class NoTcp(unittest.TestCase):
    def test_no_tcp_no_file_names_a_network_listener(self):
        found = named()
        self.assertEqual(found - set(ALLOWED), set(), "the board and its clients use `boardsock` alone")
        self.assertEqual(set(ALLOWED) - found, set(), "no longer named: take it off the list")

    def test_no_tcp_the_boards_clients_ask_the_socket_alone(self):
        for name in ("boardserver.py", "boarddial.py", "eureka_pane.py", "orch_finish.py", "deskapp.py", "deskapp_scheme.py",
                     "deskapp_panes.py", "deskapp_win.py", "deskapp_route.py", "cli_app.py", "autostart_linux.py", "cli_autostart.py"):
            with self.subTest(file=name):
                self.assertNotRegex((PKG / name).read_text(encoding="utf-8"),
                                    r"urllib\.request|HTTPConnection\(|create_connection|127\.0\.0\.1|localhost|webbrowser")


@unittest.skipUnless(proctree._linux(), "the board is Linux only")
class StartedBoard(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tmp_owner.folder("ccbridge-no-tcp-"))
        self.addCleanup(tmp_owner.remove, self.tmp)
        self.home, self.runs = self.tmp / "h", self.tmp / "runs"
        for d in (self.home, self.runs):
            d.mkdir()
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)})
        p.start()
        self.addCleanup(p.stop)

    def child(self, *argv):
        p = subprocess.Popen([sys.executable, *map(str, argv)], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, env=dict(os.environ, PYTHONPATH=str(ROOT)))

        def end():
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
            p.wait(20)
        self.addCleanup(end)
        return p

    def test_no_tcp_a_started_board_has_its_private_socket_alone(self):
        (self.home / "config.json").write_text(json.dumps({"graph_port": 8765, "remote_host": "board.example.ts.net"}))
        for argv in ((self.runs,), (8765, self.runs)):                  # the second: a starter of an earlier step
            with self.subTest(argv=len(argv)):
                p = self.child("-m", "ccbridge.graphserver", *argv)
                self.assertEqual(boardsock.wait(30)["pid"], p.pid)
                for path in ("/", "/api/runs.json", "/web/board.js"):
                    self.assertEqual(boardsock.request("GET", path)[0], 200)
                self.assertTrue(inodes(p.pid))                              # the private one is seen: the look works
                self.assertEqual(network_rows(p.pid), [])
                p.terminate()
                p.wait(20)

    def test_no_tcp_the_look_finds_a_port(self):
        p = self.child("-c", "import socket, time; a = socket.socket(); a.bind(('127.0.0.1', 0)); a.listen(); "
                             "b = socket.socket(type=socket.SOCK_DGRAM); b.bind(('127.0.0.1', 0)); time.sleep(60)")
        self.assertTrue(wait_until(lambda: len(network_rows(p.pid)) == 2, 20))
        self.assertEqual([r.split()[0] for r in network_rows(p.pid)], ["tcp", "udp"])


if __name__ == "__main__":
    unittest.main()

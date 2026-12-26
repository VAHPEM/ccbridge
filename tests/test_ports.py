# -*- coding: utf-8 -*-
"""tests/ports.py: a test's port stays its own beside other tests; no test file looks for a port and binds it later."""
import re
import socket
import subprocess
import sys
import unittest
from pathlib import Path

import ports

TESTS = Path(__file__).resolve().parent
CHILD = "import sys\nsys.path.insert(0, sys.argv[1])\nimport ports\nports.LOW, ports.HIGH = map(int, sys.argv[2:])\n" \
        "print(ports.own_port(lambda f: None))\n"


class TestPorts(unittest.TestCase):
    def other(self, low, high):
        """`own_port` in another process, from the ports low..high-1."""
        return subprocess.run([sys.executable, "-c", CHILD, str(TESTS), str(low), str(high)], text=True, timeout=30,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def test_fastsuite_ports_own_port_is_passed_by_until_given_back(self):
        back = []
        port = ports.own_port(back.append)
        self.addCleanup(lambda: [f() for f in back])
        p = self.other(port, port + 1)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("no free port", p.stderr)
        for _ in range(2):                              # a server on it, and one more after that
            with socket.socket() as s:
                s.bind(("127.0.0.1", port))
                s.listen(1)
        back.pop()()
        p = self.other(port, port + 1)
        self.assertEqual(p.stdout.strip(), str(port), p.stderr)

    def test_fastsuite_ports_own_port_passes_by_a_listening_program(self):
        port = ports.own_port(lambda f: f())            # given back at once
        with socket.socket() as s:
            s.bind(("127.0.0.1", port))
            s.listen(1)
            self.assertIn("no free port", self.other(port, port + 1).stderr)

    def test_fastsuite_ports_closed_port_refuses_and_is_taken(self):
        port = ports.closed_port(self.addCleanup)
        with self.assertRaises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", port), timeout=5)
        with socket.socket() as s, self.assertRaises(OSError):
            s.bind(("127.0.0.1", port))

    def test_fastsuite_ports_no_test_file_gives_a_found_port_away(self):
        """A `with socket...` block that binds port 0 and reads the number: the port is free again at its end."""
        found = re.compile(r"with socket\.socket\([^\n]*\n(?:[^\n]*\n){0,2}?[^\n]*\.bind\(\([^\n]*, 0\)\)|def free_port")
        hits = [f.relative_to(TESTS).as_posix() for f in sorted(TESTS.glob("*.py")) + sorted((TESTS / "macos").glob("*.py")) if f.name != Path(__file__).name
                and found.search(f.read_text(encoding="utf-8"))]
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()

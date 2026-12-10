# -*- coding: utf-8 -*-
"""health: hold checks (argv / http / tcp), defaults, timeouts, unchecked holds.

No real utmctl or ollama: argv checks run `true` / `false` / a python sleeper, http and tcp checks hit local
servers bound on port 0."""
import http.server
import os
import socket
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ccbridge import health  # noqa: E402


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        code = 200 if self.path == "/api/tags" else 503
        self.send_response(code)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


class TestArgv(unittest.TestCase):
    def test_hold_health_argv_true_up(self):
        ok, why = health.check("kali", {"hold_health": {"kali": ["/usr/bin/true"]}})
        self.assertIs(ok, True, why)

    def test_hold_health_argv_false_down(self):
        ok, why = health.check("kali", {"hold_health": {"kali": ["/usr/bin/false"]}})
        self.assertIs(ok, False)
        self.assertIn("exit 1", why)

    def test_hold_health_argv_sleeper_times_out(self):
        argv = [sys.executable, "-c", "import time; time.sleep(60)"]
        with mock.patch.object(health, "TIMEOUT", 0.5):
            t0 = time.monotonic()
            ok, why = health.check("kali", {"hold_health": {"kali": argv}})
        self.assertIs(ok, False)
        self.assertIn("timed out", why)
        self.assertLess(time.monotonic() - t0, 30)

    def test_hold_health_argv_missing_program_down(self):
        ok, why = health.check("utm", {"hold_health": {"utm": ["/nonexistent/utmctl", "status", "x"]}})
        self.assertIs(ok, False)
        self.assertIn("not found", why)

    def test_hold_health_no_shell(self):
        with mock.patch.object(health.subprocess, "Popen", side_effect=FileNotFoundError) as p:
            health.check("kali", {"hold_health": {"kali": ["echo", "$HOME; rm -rf x"]}})
        self.assertEqual(p.call_args[0][0], ["echo", "$HOME; rm -rf x"])
        self.assertFalse(p.call_args[1].get("shell"))


class TestDefaults(unittest.TestCase):
    def test_hold_health_unknown_hold_no_check(self):
        self.assertEqual(health.check("whatever", {}), (True, "no check"))

    def test_hold_health_vm_default_needs_vm_name(self):
        self.assertEqual(health.check("kali", {}), (True, "no check"))
        self.assertEqual(health.spec_for("kali", {"hold_health_vm": "Kali"}), ["utmctl", "status", "Kali"])
        self.assertEqual(health.spec_for("windows-desktop", {"hold_health_vm": {"windows-desktop": "Win11"}}),
                         ["utmctl", "status", "Win11"])
        self.assertIsNone(health.spec_for("utm", {"hold_health_vm": {"kali": "Kali"}}))

    def test_hold_health_vm_default_runs_utmctl(self):
        with mock.patch.object(health, "_argv", return_value=(True, "x")) as a:
            health.check("utm", {"hold_health_vm": "Kali"})
        self.assertEqual(a.call_args[0][0], ["utmctl", "status", "Kali"])

    def test_hold_health_ollama_default_url(self):
        self.assertEqual(health.spec_for("ollama", {}), {"http": "http://127.0.0.1:11434/api/tags"})

    def test_hold_health_configured_overrides_default(self):
        self.assertEqual(health.spec_for("ollama", {"hold_health": {"ollama": {"tcp": "h:1"}}}), {"tcp": "h:1"})

    def test_hold_health_bad_entry_none(self):
        for bad in ("true", [], [1], {"ftp": "x"}, {"http": "file:///etc/passwd"}, {"tcp": "nohost"},
                    {"tcp": "h:99999"}):
            ok, why = health.check("kali", {"hold_health": {"kali": bad}})
            self.assertIsNone(ok, (bad, why))

    def test_hold_health_unchecked(self):
        self.assertEqual(health.unchecked({}), ["kali", "utm", "windows-desktop"])
        self.assertEqual(health.unchecked({"hold_health_vm": "Kali", "hold_health": {}}), [])
        self.assertEqual(health.unchecked({"hold_health": {"utm": {"tcp": "h:22"}}}), ["kali", "windows-desktop"])


class TestNetwork(unittest.TestCase):
    def test_hold_health_http_local_server(self):
        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        with mock.patch.object(health, "OLLAMA_URL", base + "/api/tags"):
            ok, why = health.check("ollama", {})
        self.assertIs(ok, True, why)
        ok, why = health.check("ollama", {"hold_health": {"ollama": {"http": base + "/down"}}})
        self.assertIs(ok, False)
        self.assertIn("503", why)

    def free_port(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    def test_hold_health_http_refused_down(self):
        url = f"http://127.0.0.1:{self.free_port()}/api/tags"
        self.assertIs(health.check("ollama", {"hold_health": {"ollama": {"http": url}}})[0], False)

    def test_hold_health_tcp(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        self.addCleanup(s.close)
        ok, why = health.check("kali", {"hold_health": {"kali": {"tcp": f"127.0.0.1:{s.getsockname()[1]}"}}})
        self.assertIs(ok, True, why)
        ok, _ = health.check("kali", {"hold_health": {"kali": {"tcp": f"127.0.0.1:{self.free_port()}"}}})
        self.assertIs(ok, False)


if __name__ == "__main__":
    unittest.main()

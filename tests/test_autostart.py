# -*- coding: utf-8 -*-
"""`ccbridge serve`, and `ccbridge autostart` refused in a worker (test_autostart_*), with a temporary HOME. Install,
uninstall and status: tests/test_linux_autostart.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from board_http import allow_board  # noqa: E402
from test_ccbridge import Base  # noqa: E402


class TestAutostart(Base):
    def setUp(self):
        super().setUp()
        self.fhome = self.tmp / "userhome"
        self.fhome.mkdir()
        self.aenv = {"HOME": str(self.fhome)}

    def test_autostart_refused_inside_worker(self):
        for cmd in (("autostart", "install"), ("serve",)):
            p = self.cc(*cmd, check=False, extra_env=dict(self.aenv, CLAUDECODE="1"))
            self.assertEqual(p.returncode, 2)
        self.assertEqual(list(self.fhome.iterdir()), [])

    def test_autostart_serve_starts_board_once_then_exits(self):
        allow_board(self.addCleanup, self.home, self.env)
        p = self.cc("serve", extra_env=self.aenv)
        self.assertIn("started", p.stdout)
        p = self.cc("serve", extra_env=self.aenv)
        self.assertIn("already running", p.stdout)

# -*- coding: utf-8 -*-
"""The suite never reaches the real desktop or systemd (tests/no_real_terminal.py): notify-send, systemctl and the others
resolve to the shims in tests/no_terminal_bin for this process and every child, and a test that reaches one fails."""
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import ROOT, Base  # noqa: E402

import no_real_terminal  # noqa: E402

TESTS = Path(__file__).resolve().parent


class TestNoRealTerminal(Base):
    def test_no_real_terminal_shims_first_on_path(self):
        for name in ("notify-send", "systemctl", "systemd-run", "loginctl", "busctl", "claude"):
            self.assertEqual(shutil.which(name), os.path.join(no_real_terminal.BIN, name))
            self.assertEqual(shutil.which(name, path=self.env["PATH"]), os.path.join(no_real_terminal.BIN, name))
        p = subprocess.run(["systemctl", "beep"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("refused in tests", p.stderr)
        log = os.environ[no_real_terminal.LOG_ENV]
        self.assertEqual(no_real_terminal.calls(log), ["systemctl beep"])
        open(log, "w").close()                   # this test reached the shim on purpose: the guard is not tripped

    def test_no_real_terminal_guard_fails_a_test_that_reaches_the_desktop_or_systemd(self):
        inner = self.tmp / "inner"
        inner.mkdir()
        (inner / "test_inner.py").write_text(textwrap.dedent("""
            import subprocess
            def test_logins():
                subprocess.run(["loginctl", "list-sessions"], capture_output=True)
            def test_unit():
                subprocess.run(["systemctl", "--user", "stop", "x"], capture_output=True)
            def test_quiet():
                pass
        """))
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(TESTS), str(ROOT)]))
        p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no_real_terminal",
                            str(inner)], capture_output=True, text=True, env=env, cwd=str(inner), timeout=120)
        out = p.stdout + p.stderr
        self.assertEqual(p.returncode, 1, out)
        self.assertIn("3 passed, 2 errors", out)
        self.assertIn("reached a real program", out)
        self.assertIn("loginctl list-sessions", out)
        self.assertIn("systemctl --user stop x", out)

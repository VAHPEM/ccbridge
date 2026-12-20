# -*- coding: utf-8 -*-
"""The suite never opens a real Terminal window (tests/no_real_terminal.py): osascript / open resolve to the shims in
tests/no_terminal_bin for this process and every child, a test that reaches one fails, and `ccbridge cleanup` /
a job's window in a test reach only the shims."""
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import ROOT, Base  # noqa: E402

import no_real_terminal  # noqa: E402
from mac_only import mac_only  # noqa: E402

TESTS = Path(__file__).resolve().parent


class TestNoRealTerminal(Base):
    def test_no_real_terminal_shims_first_on_path(self):
        for name in ("osascript", "open"):
            self.assertEqual(shutil.which(name), os.path.join(no_real_terminal.BIN, name))
            self.assertEqual(shutil.which(name, path=self.env["PATH"]), os.path.join(no_real_terminal.BIN, name))
        p = subprocess.run(["osascript", "-e", "beep"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("blocked by the ccbridge test suite", p.stderr)
        log = os.environ[no_real_terminal.LOG_ENV]
        self.assertEqual(no_real_terminal.calls(log), ["osascript -e beep"])
        open(log, "w").close()                   # this test reached the shim on purpose: the guard is not tripped

    @mac_only("Terminal windows")
    def test_no_real_terminal_cleanup_cli_reaches_only_the_shim(self):
        p = self.cc("cleanup", check=False)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("could not open the helper Terminal window", p.stdout + p.stderr)
        log = os.environ[no_real_terminal.LOG_ENV]
        [call] = no_real_terminal.calls(log)
        self.assertEqual(call, "open -g -a Terminal %s" % (self.home / "ccbridge.terminal"))  # the shared settings
        spool = self.home / "window-requests"    # a request was queued for the launcher, then removed: open failed
        self.assertTrue(spool.is_dir())
        self.assertEqual(sorted(spool.iterdir()), [])
        open(log, "w").close()

    def test_no_real_terminal_guard_fails_a_test_that_reaches_osascript_or_open(self):
        inner = self.tmp / "inner"
        inner.mkdir()
        (inner / "test_inner.py").write_text(textwrap.dedent("""
            import subprocess
            def test_osascript():
                subprocess.run(["osascript", "-e", "display notification \\"x\\""], capture_output=True)
            def test_open_terminal():
                subprocess.run(["open", "-a", "Terminal", "/tmp/x.command"], capture_output=True)
            def test_quiet():
                pass
        """))
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(TESTS), str(ROOT)]))
        p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no_real_terminal",
                            str(inner)], capture_output=True, text=True, env=env, cwd=str(inner), timeout=120)
        out = p.stdout + p.stderr
        self.assertEqual(p.returncode, 1, out)
        self.assertIn("3 passed, 2 errors", out)
        self.assertIn("reached osascript / open", out)
        self.assertIn("osascript -e display notification", out)
        self.assertIn("open -a Terminal /tmp/x.command", out)

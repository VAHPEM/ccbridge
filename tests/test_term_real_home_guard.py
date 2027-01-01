# -*- coding: utf-8 -*-
"""Orchestrator finding L1: the suite can never create pane state or pane hosts under the real ccbridge home, and a
host a test leaves running is stopped and named (tests/term_guard.py, wired in tests/conftest.py). The refusal is
tested on a stand-in home (never the real one: a broken guard must not write there)."""
import os
import pwd
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import term_guard
from term_helpers import ROOT, TermBase, alive, sh, wait_until

from ccbridge import config, termsess


class TestRealHomeGuard(TermBase):
    def test_real_home_guard_installed_for_the_real_home(self):
        self.assertEqual(term_guard.ENV, config.FORBID_VAR)
        real = os.path.realpath(os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".ccbridge"))
        self.assertIn(real, os.environ[config.FORBID_VAR].split(os.pathsep))

    def test_real_home_guard_refuses_forbidden_home(self):
        fake = Path(tempfile.mkdtemp(prefix="ccbf", dir="/tmp"))
        self.addCleanup(lambda: __import__("shutil").rmtree(fake, True))
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(fake),
                                          config.FORBID_VAR: os.environ[config.FORBID_VAR] + os.pathsep + str(fake)}):
            for call in (lambda: termsess.start("k", str(self.repo), 0, command=sh("exec /bin/cat")),
                         lambda: termsess.status("k", 0), lambda: termsess.stop("k", 0),
                         lambda: termsess.pane_dir("k", 1)):
                with self.assertRaises(termsess.TermError) as cm:
                    call()
                self.assertIn("refused", str(cm.exception))
        self.assertEqual(list(fake.iterdir()), [])                 # nothing created
        self.assertEqual(termsess.status("k", 0)["state"], "stopped")   # the test's own home still works

    def test_real_home_guard_children_inherit_it(self):
        fake = tempfile.mkdtemp(prefix="ccbf", dir="/tmp")
        self.addCleanup(lambda: __import__("shutil").rmtree(fake, True))
        env = dict(os.environ, CCBRIDGE_HOME=fake, **{config.FORBID_VAR: os.environ[config.FORBID_VAR]
                                                      + os.pathsep + fake})
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from ccbridge import config, termsess\n"
                "try:\n    termsess.term_dir(); print('CREATED')\nexcept termsess.TermError: print('REFUSED')")
        r = subprocess.run([sys.executable, "-c", code, str(ROOT)], env=env, capture_output=True, text=True,
                           timeout=30)
        self.assertEqual(r.stdout.strip(), "REFUSED", r.stderr)
        self.assertEqual(os.listdir(fake), [])

    def test_real_home_guard_leftover_host_stopped_and_named(self):
        before = termsess.start
        rec = term_guard.Recorder(termsess)
        with rec:
            # far longer than the wait below: only the guard may end this pane
            termsess.start("left", str(self.repo), 0, command=sh("exec /bin/sleep 600"))
        self.assertIs(termsess.start, before)                       # the wrapper is gone again
        st = termsess.read_state(termsess.pane_dir("left", 0))
        self.assertTrue(alive(st["host_pid"]))
        left = rec.leftovers(grace=0.2)
        self.assertEqual(left, [str(termsess.pane_dir("left", 0))])
        self.assertTrue(wait_until(lambda: not alive(st["host_pid"]) and not alive(st["child_pid"]), timeout=60))
        self.assertEqual(rec.leftovers(grace=0.2), [])              # stopped: nothing left any more

    def test_real_home_guard_watches_only_names_this_code_writes(self):
        with tempfile.TemporaryDirectory() as h:
            os.mkdir(os.path.join(h, "term"))
            for n in ("0123456789abcdef", "sessions.json", "orchestrator.token", "board.secret", "x.tmp"):
                Path(h, "term", n).touch()
            with mock.patch.object(term_guard, "real_homes", return_value=[h]):
                self.assertEqual(term_guard.real_entries(),
                                 {"0123456789abcdef", "sessions.json", "orchestrator.token"})


if __name__ == "__main__":
    unittest.main()

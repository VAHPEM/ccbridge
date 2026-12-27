# -*- coding: utf-8 -*-
"""Asking `ps` for one process: Linux procps `-q` (this process only) instead of `-p` (reads every process)."""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ccbridge import jobs, proctree, ptyhost  # noqa: E402


def _fake_run(seen):
    def run(argv, **kw):
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
    return run


def _steady(run):
    return run(), lambda words: words


class PsOneFlag(unittest.TestCase):
    def _flag(self, platform, call):
        seen = []
        with mock.patch.object(sys, "platform", platform), \
                mock.patch.object(proctree, "steady", _steady), \
                mock.patch.object(subprocess, "run", _fake_run(seen)):
            call()
        self.assertEqual(len(seen), 1, seen)
        return seen[0]

    def test_jobs_row_uses_q_on_linux_p_elsewhere(self):
        argv = self._flag("linux", lambda: jobs._row(1234))
        self.assertIn("-q", argv)
        self.assertNotIn("-p", argv)
        argv = self._flag("darwin", lambda: jobs._row(1234))
        self.assertIn("-p", argv)
        self.assertNotIn("-q", argv)

    def test_proc_info_uses_q_on_linux_p_elsewhere(self):
        argv = self._flag("linux", lambda: ptyhost.proc_info(1234))
        self.assertIn("-q", argv)
        self.assertNotIn("-p", argv)
        argv = self._flag("darwin", lambda: ptyhost.proc_info(1234))
        self.assertIn("-p", argv)
        self.assertNotIn("-q", argv)

    @unittest.skipUnless(sys.platform.startswith("linux"), "the -q flag is Linux-only")
    def test_jobs_row_uses_q_unpatched_on_linux(self):
        seen = []
        with mock.patch.object(proctree, "steady", _steady), \
                mock.patch.object(subprocess, "run", _fake_run(seen)):
            jobs._row(1234)
        self.assertIn("-q", seen[0])


class PsOneLiveDead(unittest.TestCase):
    def _dead_pid(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        pid = p.pid
        p.terminate()
        p.wait()
        return pid

    def test_living_pid_found(self):
        self.assertIsNotNone(jobs._row(os.getpid()))
        self.assertIsNotNone(ptyhost.proc_info(os.getpid()))

    def test_dead_pid_not_found(self):
        pid = self._dead_pid()
        self.assertIsNone(jobs._row(pid))
        self.assertIsNone(ptyhost.proc_info(pid))


if __name__ == "__main__":
    unittest.main()

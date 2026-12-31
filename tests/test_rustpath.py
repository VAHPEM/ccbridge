# -*- coding: utf-8 -*-
"""rustpath.add: a job finds plain `cargo` when its PATH has none, `runner.child_env` and `ledgerio.helper_env` call it."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ccbridge import ledgerio, runner, rustpath  # noqa: E402


class RustPath(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ccb-rustpath-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(os.path.realpath(tmp.name))
        self.chain = self.home / ".rustup" / "toolchains" / "stable-x86_64-test" / "bin"
        self.proxies = self.home / ".cargo" / "bin"
        self.empty = str(self.home / "empty")

    def tool(self, folder):
        folder.mkdir(parents=True)
        (folder / "cargo").write_text("#!/bin/sh\n")
        os.chmod(str(folder / "cargo"), 0o755)

    def path(self, path):
        return rustpath.add({"HOME": str(self.home), "PATH": path})["PATH"]

    def test_rustpath_appends_the_toolchain_then_the_proxies(self):
        self.tool(self.chain)
        self.assertEqual(self.path(self.empty), os.pathsep.join([self.empty, str(self.chain), str(self.proxies)]))

    def test_rustpath_a_cargo_on_path_or_no_toolchain_changes_nothing(self):
        self.assertEqual(self.path(self.empty), self.empty)
        self.tool(self.chain)
        self.tool(self.home / "own")
        self.assertEqual(self.path(str(self.home / "own")), str(self.home / "own"))

    def test_rustpath_a_job_environment_has_it(self):
        self.tool(self.chain)
        with mock.patch.dict(os.environ, {"HOME": str(self.home), "PATH": self.empty}, clear=True):
            self.assertIn(str(self.chain), runner.child_env()["PATH"].split(os.pathsep))

    def test_rustpath_a_plan_verify_environment_has_it(self):
        self.tool(self.chain)
        env = ledgerio.helper_env("/nowhere", base={"HOME": str(self.home), "PATH": self.empty})
        self.assertIn(str(self.chain), env["PATH"].split(os.pathsep))


if __name__ == "__main__":
    unittest.main()

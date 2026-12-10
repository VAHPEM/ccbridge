# -*- coding: utf-8 -*-
"""W6-A: `config.save` refuses a home CCBRIDGE_TEST_FORBID_HOME lists (the suite's real homes, tests/term_guard.py):
a test that forgets its scratch CCBRIDGE_HOME can no longer overwrite the real `~/.ccbridge/config.json`. Tested on
stand-in homes only (a broken guard must not write the real one)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ccbridge import config, eureka_store, termsess

ROOT = Path(__file__).resolve().parent.parent
ORIGINAL = '{"notify": true}\n'


class TestConfigForbidHome(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="ccbcfg", dir="/tmp"))
        self.other = Path(tempfile.mkdtemp(prefix="ccbcfo", dir="/tmp"))
        for d in (self.home, self.other):
            self.addCleanup(shutil.rmtree, d, True)
        (self.home / "config.json").write_text(ORIGINAL, encoding="utf-8")

    def env(self, forbid):
        return {"CCBRIDGE_HOME": str(self.home), config.FORBID_VAR: forbid}

    def assert_untouched(self):
        self.assertEqual((self.home / "config.json").read_text(encoding="utf-8"), ORIGINAL)
        self.assertEqual(sorted(os.listdir(self.home)), ["config.json"])     # no config.lock, no temp file

    def test_one_variable_shared(self):
        self.assertEqual(config.FORBID_VAR, "CCBRIDGE_TEST_FORBID_HOME")
        self.assertIs(termsess.FORBID_VAR, config.FORBID_VAR)
        self.assertIs(eureka_store.FORBID_VAR, config.FORBID_VAR)

    def test_save_refused_under_forbidden_home(self):
        for forbid in (str(self.home), str(self.other) + os.pathsep + str(self.home),
                       str(self.home) + "/.",      # compared after realpath, like termsess / eureka_store
                       ):
            with self.subTest(forbid=forbid), mock.patch.dict(os.environ, self.env(forbid)):
                for updates in ({"notify": False}, lambda cur: {"notify": False}):
                    with self.assertRaises(RuntimeError) as cm:
                        config.save(updates)
                    self.assertIn(config.FORBID_VAR, str(cm.exception))
                    self.assertIn("refused", str(cm.exception))
                    self.assert_untouched()

    def test_save_refused_through_a_symlinked_home(self):
        link = Path(tempfile.mkdtemp(prefix="ccbcfl", dir="/tmp")) / "home"
        self.addCleanup(shutil.rmtree, link.parent, True)
        link.symlink_to(self.home)
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(link), config.FORBID_VAR: str(self.home)}):
            with self.assertRaises(RuntimeError):
                config.save({"notify": False})
        self.assert_untouched()

    def test_save_allowed_when_unset_or_another_home(self):
        for forbid in ("", str(self.other), os.pathsep):
            with self.subTest(forbid=forbid), mock.patch.dict(os.environ, self.env(forbid)):
                if not forbid:
                    del os.environ[config.FORBID_VAR]
                (self.home / "config.json").write_text(ORIGINAL, encoding="utf-8")
                config.save({"notify": False})
                self.assertIs(json.loads((self.home / "config.json").read_text(encoding="utf-8"))["notify"], False)

    def test_child_process_refused(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from ccbridge import config; "
                "config.save({'notify': False})")
        env = dict(os.environ, **self.env(str(self.home)))
        r = subprocess.run([sys.executable, "-c", code, str(ROOT)], env=env, capture_output=True, text=True,
                           timeout=60, stdin=subprocess.DEVNULL)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn(config.FORBID_VAR, r.stderr)
        self.assert_untouched()
        env[config.FORBID_VAR] = str(self.other)                      # another home forbidden: this one is written
        r = subprocess.run([sys.executable, "-c", code, str(ROOT)], env=env, capture_output=True, text=True,
                           timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIs(json.loads((self.home / "config.json").read_text(encoding="utf-8"))["notify"], False)


if __name__ == "__main__":
    unittest.main()

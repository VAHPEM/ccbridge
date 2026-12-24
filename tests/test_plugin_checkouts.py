# -*- coding: utf-8 -*-
"""The core suite loads both plugins from the plugin checkouts (`tests/plugin_checkouts.py`): env
`CCBRIDGE_MAST_SRC` / `CCBRIDGE_TOKAUDIT_SRC`, default beside the main checkout, else in the real home,
in this process and in the children the tests start (`bin/ccbridge`), also when a test sets HOME to a temporary
dir; a missing checkout fails the tests that need it with ONE line naming the variable."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import hermetic_env
import plugin_checkouts

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ccbridge import config, ext  # noqa: E402


def pkg_dir(name):
    return os.path.join(plugin_checkouts.PATHS[name], "ccbridge_" + name)


class CheckoutBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ccb-plugco-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.home, self.uhome = self.tmp / "ccbhome", self.tmp / "uhome"
        self.home.mkdir()
        self.uhome.mkdir()
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home), "HOME": str(self.uhome)})
        p.start()
        self.addCleanup(p.stop)
        ext.reset()
        self.addCleanup(ext.reset)


class TestPluginCheckout(CheckoutBase):
    def test_plugin_checkout_paths_resolved_from_the_real_home(self):
        for name, var in plugin_checkouts.VARS.items():
            self.assertNotIn(var, os.environ)           # scrubbed like every CCBRIDGE_* variable, read before
            self.assertNotEqual(os.path.commonpath([plugin_checkouts.PATHS[name], str(self.uhome)]), str(self.uhome))
            self.assertFalse(name in plugin_checkouts.MISSING, plugin_checkouts.MISSING.get(name))

    def test_plugin_checkout_in_process_with_a_temporary_home(self):
        self.assertEqual(os.path.expanduser("~"), str(self.uhome))
        for name in ("mast", "tokaudit"):
            mod = getattr(ext, name)()
            self.assertIsNotNone(mod, ext.status(name))
            self.assertEqual(os.path.dirname(os.path.realpath(mod.__file__)), pkg_dir(name))
            self.assertEqual(ext.plugin_dir(name), (plugin_checkouts.PATHS[name], False))

    def test_plugin_checkout_configured_path_wins(self):
        (self.home / "config.json").write_text(json.dumps({"plugins": {"mast": str(self.tmp / "none")}}))
        self.assertEqual(ext.plugin_dir("mast"), (str(self.tmp / "none"), True))
        self.assertIn("absent", ext.status("mast")[1])

    def test_plugin_checkout_real_plugin_dir_is_the_default_repo(self):
        real = ext.plugin_dir.real
        self.assertEqual(real("mast"), (str(self.uhome / "ccbridge-mast"), False))
        self.assertEqual(real("tokaudit"), (str(self.uhome / "ccbridge-tokaudit"), False))
        self.assertEqual(config.DEFAULTS["plugins"], {"mast": "~/ccbridge-mast", "tokaudit": "~/ccbridge-tokaudit"})

    def test_plugin_checkout_bin_ccbridge_child_with_a_temporary_home(self):
        code = ("from ccbridge import ext; import os; "
                "print(os.path.realpath(ext.mast().__file__)); print(os.path.realpath(ext.tokaudit().__file__))")
        p = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=dict(os.environ),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(p.stdout.split(), [os.path.join(pkg_dir(n), "__init__.py") for n in ("mast", "tokaudit")])
        fake = str(ROOT / "tests" / "fake_claude.py")            # doctor asks it for its version and login
        p = subprocess.run([str(ROOT / "bin" / "ccbridge"), "doctor"], cwd=str(self.tmp),
                           env=dict(os.environ, CCBRIDGE_CLAUDE=fake),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=120)
        rows = [ln for ln in p.stdout.splitlines() if "plugin:" in ln]
        self.assertEqual(rows, [f"OK   mast plugin: from {plugin_checkouts.PATHS['mast']}",
                                f"OK   token audit plugin: from {plugin_checkouts.PATHS['tokaudit']}"], p.stdout)

    def test_plugin_checkout_missing_fails_with_one_line(self):
        probe = self.tmp / "probe"
        probe.mkdir()
        (probe / "test_needs_mast.py").write_text(
            "import os\ndef test_needs_mast():\n"
            f"    os.environ['CCBRIDGE_HOME'] = {str(self.home)!r}\n"     # the real config.json's `plugins` would win
            "    from ccbridge import ext\n    ext.reset()\n    assert ext.mast() is not None\n")
        env = dict(hermetic_env.AT_START[0], CCBRIDGE_MAST_SRC=str(self.tmp / "no-checkout"),   # real HOME: pytest
                   PYTHONPATH=os.pathsep.join([str(ROOT / "tests"), str(ROOT)]))
        p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "conftest",
                            str(probe)], cwd=str(probe), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True, timeout=300)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("1 failed", p.stdout)
        want = (f"ccbridge tests: no ccbridge-mast plugin checkout at {self.tmp / 'no-checkout'} "
                "(set CCBRIDGE_MAST_SRC to a ccbridge-mast checkout)")
        self.assertEqual([ln for ln in p.stdout.splitlines() if "CCBRIDGE_MAST_SRC" in ln].count(want), 1, p.stdout)


if __name__ == "__main__":
    unittest.main()

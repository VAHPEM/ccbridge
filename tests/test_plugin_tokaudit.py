# -*- coding: utf-8 -*-
"""The token audit as a plugin (`plugins/tokaudit/ccbridge_tokaudit/`): its own tests (run here in a child pytest, so
the suite keeps covering them), that core imports none of it, and what core does without it (plugin absent or
broken): no tick line, no attention item, no board block, nothing excluded, `ccbridge audit` exits 2."""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import hermetic_env

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ccbridge import cli, config, ext, orchestrator, tasks, termalias, webusage  # noqa: E402

PKG = ROOT / "plugins" / "tokaudit" / "ccbridge_tokaudit"


class TestPluginTokauditSuite(unittest.TestCase):
    def test_plugin_tokaudit_own_tests_pass(self):
        env = dict(hermetic_env.AT_START[0] if hermetic_env.AT_START else os.environ)
        cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "plugins/tokaudit/tests"]
        p = subprocess.run(cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True, timeout=900)
        self.assertEqual(p.returncode, 0, f"the token-audit plugin's tests failed; run `{' '.join(cmd[1:])}` in "
                                          f"{ROOT}. Tail:\n{p.stdout[-6000:]}")

    def test_plugin_tokaudit_one_session_keeps_the_terminal_guard_of_the_inherited_home(self):
        """`pytest tests plugins`: the plugin conftest must not re-run tests/conftest.py (it would drop the
        inherited CCBRIDGE_HOME from CCBRIDGE_TEST_FORBID_HOME)."""
        with tempfile.TemporaryDirectory() as d:
            home = os.path.realpath(d)
            probe = ROOT / "tests" / "test_zz_guard_probe.py"
            probe.write_text("import os\n\ndef test_probe():\n"
                             "    open(os.environ['PROBE_OUT'], 'w').write(os.environ.get('CCBRIDGE_TEST_FORBID_HOME', ''))\n")
            try:
                env = dict(os.environ, CCBRIDGE_HOME=home, PROBE_OUT=os.path.join(home, "out"))
                p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(probe),
                                    "plugins/tokaudit/tests/test_token_audit_policy.py"], cwd=str(ROOT), env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True,
                                   timeout=300)
                self.assertEqual(p.returncode, 0, p.stdout[-3000:])
                self.assertIn(home, open(os.path.join(home, "out")).read().split(os.pathsep))
            finally:
                probe.unlink()

    def test_plugin_tokaudit_is_ok_and_core_imports_none_of_it(self):
        ext.reset()
        self.assertEqual(ext.status("tokaudit"), (True, ""))
        bad = re.compile(r"^\s*(from|import)\s.*\b(tokaudit\w*|cli_audit|ccbridge_tokaudit)\b", re.M)
        for p in sorted((ROOT / "ccbridge").glob("*.py")):
            self.assertIsNone(bad.search(p.read_text(encoding="utf-8")), p.name)
        for p in sorted(PKG.glob("*.py")):          # inside the plugin core is imported absolutely
            self.assertNotRegex(p.read_text(encoding="utf-8"), r"(?m)^\s*from \.\.", p.name)


class Without(unittest.TestCase):
    """A hermetic home whose `plugins.tokaudit` is an empty directory."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ccb-notok-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.plugin = self.tmp / "empty"
        for d in (self.home, self.plugin):
            d.mkdir()
        (self.home / "config.json").write_text(json.dumps({"plugins": {"tokaudit": str(self.plugin)}}))
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)})
        p.start()
        self.addCleanup(p.stop)
        saved = {k: v for k, v in sys.modules.items() if k.split(".")[0] == "ccbridge_tokaudit"}
        self.addCleanup(lambda: (sys.modules.update(saved), ext.reset()))
        ext.reset()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()


class TestPluginTokauditAbsent(Without):
    def test_plugin_tokaudit_absent_status(self):
        ok, why = ext.status("tokaudit")
        self.assertFalse(ok)
        self.assertIn("absent", why)
        self.assertTrue(ext.absent("tokaudit"))

    def test_plugin_tokaudit_absent_hooks_give_core_defaults(self):
        cfg = config.load()
        self.assertEqual(orchestrator.token_audit_step(cfg), [])
        self.assertEqual(orchestrator.token_audit_items(cfg), [])
        self.assertIsNone(webusage._audit(str(self.tmp), 0.0, cfg, []))
        self.assertIsNone(ext.call("tokaudit", "follow"))
        self.assertEqual(termalias.spellings(str(self.tmp), []), [str(self.tmp)])

    def test_plugin_tokaudit_absent_tick_board_and_usage(self):
        t = tasks.new_task("held follow-up", repo=str(self.tmp), mode="beacon")
        t.update(status=tasks.HELD, token_audit="some-repo-key")        # no followup_items without the plugin
        cfg = config.load()
        _text, items = orchestrator.board_items(cfg, factory=True)
        self.assertEqual([i for i in items if i.get("kind") == "audit"], [])
        code, out, err = self.run_cli("tick", "--no-window")
        self.assertEqual((code, err), (0, ""), out)
        self.assertNotIn("token audit", out)
        runs = [{"id": "r1", "project": "p", "repo": str(self.tmp), "status": "running"}]
        repos = [{"project": "p", "repo": str(self.tmp)}]
        self.addCleanup(lambda: [c.clear() for c in (webusage._sums, webusage._names, webusage._cache)])
        webusage.annotate(str(self.home / "runs"), runs, repos, 1000.0)
        self.assertIsNone(repos[0]["audit"])

    def test_plugin_tokaudit_usage_str_root_keys(self):
        """`webusage` keys its caches by a `str` root; a `Path` here broke test_webruns_incremental run after it."""
        runs = [{"id": "r1", "project": "p", "repo": str(self.tmp), "status": "running"}]
        repos = [{"project": "p", "repo": str(self.tmp)}]
        self.addCleanup(lambda: [c.clear() for c in (webusage._sums, webusage._names, webusage._cache)])
        webusage.annotate(str(self.home / "runs"), runs, repos, 1000.0)
        keys = [k for c in (webusage._sums, webusage._names) for k in c]
        self.assertTrue(keys)
        self.assertTrue(all(isinstance(k[0], str) for k in keys), keys)

    def test_plugin_tokaudit_absent_audit_command_exits_2(self):
        for argv in (["audit"], ["audit", "status"], ["audit", "run", "x", "--days", "3"], ["audit", "--help"],
                     ["audit", "reset", str(self.tmp)], ["audit", "ack", str(self.tmp)]):
            code, out, err = self.run_cli(*argv)
            self.assertEqual((code, out), (2, ""), argv)
            self.assertIn("ccbridge-tokaudit not installed", err, argv)
        self.assertFalse((self.home / "audits").exists())

    def test_plugin_tokaudit_broken_gives_the_same(self):
        pkg = self.plugin / "ccbridge_tokaudit"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("raise RuntimeError('broken')\n")
        ext.reset()
        code, _out, err = self.run_cli("audit", "status")
        self.assertEqual(code, 2)
        self.assertIn("ccbridge-tokaudit unavailable", err)
        self.assertIn("broken", err)
        self.assertNotIn("not installed", err)
        self.assertEqual(orchestrator.token_audit_step(config.load()), [])

    def test_plugin_tokaudit_add_parser_that_raises_half_way(self):
        pkg = self.plugin / "ccbridge_tokaudit"
        pkg.mkdir()
        (pkg / "__init__.py").write_text(
            "API_VERSION = 1\n"
            "def _no(*a, **kw):\n    return None\n"
            "tick_step = items = followup_items = board_info = excluded = all_states = follow = _no\n"
            "def add_parser(sub):\n    sub.add_parser('audit')\n    raise RuntimeError('half')\n")
        ext.reset()
        self.assertTrue(ext.status("tokaudit")[0])
        code, _out, err = self.run_cli("audit", "status")
        self.assertEqual(code, 2)
        self.assertIn("ccbridge-tokaudit unavailable", err)


class TestSuiteCommandNamesPlugins(unittest.TestCase):
    """The moved tests must stay in every whole-suite run: each place naming ccbridge's suite command lists plugins."""
    def test_plugin_suite_command_includes_plugins(self):
        self.assertEqual(config.DEFAULTS["merge_suite"]["ccbridge"], "python3 -m pytest -q -p no:cacheprovider tests plugins")
        repos = json.loads((ROOT / "ccbridge" / "orchestrator_rules" / "repos.json").read_text())
        self.assertEqual(repos["ccbridge"]["check"], "python3 -m pytest tests plugins -q")


if __name__ == "__main__":
    unittest.main()

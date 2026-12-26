# -*- coding: utf-8 -*-
"""tests/run_suite.sh, the one suite runner (config `merge_suite`, repos.json's ccbridge `check`): no arguments ->
core `tests`, then each plugin checkout's tests against this tree (CCBRIDGE_SRC); a missing checkout -> non-zero and
one line; ids -> exactly those, plugin ids (printed absolute) back in their checkout; the merge queue's FAILED parse
and re-run argv work with it. A fake `python3` on PATH records argv / cwd / env: no real pytest runs here."""
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tests" / "run_suite.sh"

import sys  # noqa: E402
sys.path.insert(0, str(ROOT))
from ccbridge import config, mergeq_patch  # noqa: E402

FAKE = r"""#!/bin/sh
{ printf 'CALL\t%s\t%s\t%s' "$(pwd -P)" "${CCBRIDGE_SRC-<unset>}" "${CCBRIDGE_MAST_SRC-}"
  for a in "$@"; do printf '\t%s' "$a"; done; printf '\n'; } >> "$FAKE_LOG"
if [ -n "${FAKE_FAIL_IN-}" ] && [ "$(pwd -P)" = "$FAKE_FAIL_IN" ]; then
  echo "FAILED tests/test_x.py::T::test_y - AssertionError: boom"
  echo "ERROR tests/test_z.py - ImportError"
  exit 1
fi
exit 0
"""
PYTEST = ["-m", "pytest", "-q", "-p", "no:cacheprovider"]


class RunSuiteBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ccb-runsuite-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        (self.bin / "python3").write_text(FAKE)
        os.chmod(self.bin / "python3", 0o755)
        self.log = self.tmp / "calls.log"
        self.home = self.tmp / "home"
        self.mast = self.checkout("mast", self.home / "ccbridge-mast")      # the defaults under HOME
        self.tok = self.checkout("tokaudit", self.home / "ccbridge-tokaudit")
        tree = self.tmp / "lone" / "ccbridge"         # nothing beside it: the defaults under HOME
        (tree / "tests").mkdir(parents=True)
        for f in ("run_suite.sh", "sibling.sh"):
            shutil.copy2(str(ROOT / "tests" / f), str(tree / "tests" / f))
        self.tree = str(tree)

    def checkout(self, name, d):
        (d / ("ccbridge_" + name)).mkdir(parents=True)
        (d / ("ccbridge_" + name) / "__init__.py").write_text("API_VERSION = 1\n")
        (d / "tests").mkdir()
        return str(d)

    def run_suite(self, *args, cmd=None, **env):
        e = {k: v for k, v in os.environ.items() if not k.startswith("CCBRIDGE_")}
        e.update(PATH=f"{self.bin}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}", HOME=str(self.home),
                 FAKE_LOG=str(self.log), CCBRIDGE_SUITE_JOBS="1", CCBRIDGE_SUITE_TMP="shared", **env)    # in parallel:
        # tests/test_fastsuite.py; a private /tmp: tests/test_suite_tmp.py
        argv = list(cmd) if cmd else [str(SCRIPT), *args]
        return subprocess.run(argv, cwd=self.tree, env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=60, stdin=subprocess.DEVNULL)

    def calls(self):
        if not self.log.exists():
            return []
        return [ln.split("\t")[1:] for ln in self.log.read_text().splitlines()]


class TestRunSuite(RunSuiteBase):
    def test_run_suite_is_executable_bash(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))
        self.assertEqual(SCRIPT.read_text().splitlines()[0], "#!/bin/bash")

    def test_run_suite_no_args_core_then_each_checkout_against_the_tree(self):
        p = self.run_suite()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.calls(), [
            [self.tree, "<unset>", self.mast, *PYTEST, "tests"],
            [self.mast, self.tree, self.mast, *PYTEST, "tests"],
            [self.tok, self.tree, self.mast, *PYTEST, "tests"]])

    def test_run_suite_env_checkouts_override_the_defaults(self):
        mast = self.checkout("mast", self.tmp / "elsewhere" / "m")
        tok = self.checkout("tokaudit", self.tmp / "elsewhere" / "t")
        p = self.run_suite(CCBRIDGE_MAST_SRC=mast, CCBRIDGE_TOKAUDIT_SRC=tok)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([c[0] for c in self.calls()], [self.tree, mast, tok])
        self.assertEqual({c[2] for c in self.calls()}, {mast})              # core sees the same checkout

    def test_run_suite_missing_checkout_nonzero_one_line(self):
        for var, name in (("CCBRIDGE_MAST_SRC", "mast"), ("CCBRIDGE_TOKAUDIT_SRC", "tokaudit")):
            with self.subTest(var=var):
                if self.log.exists():
                    self.log.unlink()
                missing = str(self.tmp / "no-such-checkout")
                p = self.run_suite(**{var: missing})
                self.assertNotEqual(p.returncode, 0)
                self.assertEqual(p.stderr.splitlines(), [f"run_suite: no ccbridge-{name} checkout at {missing} "
                                                         f"(set {var} to a ccbridge-{name} checkout)"])
                self.assertEqual(self.calls(), [])                          # nothing ran

    def test_run_suite_a_failing_part_fails_the_run_and_the_rest_still_runs(self):
        p = self.run_suite(FAKE_FAIL_IN=self.mast)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual([c[0] for c in self.calls()], [self.tree, self.mast, self.tok])
        p = self.run_suite(FAKE_FAIL_IN=self.tree)
        self.assertEqual(p.returncode, 1)

    def test_run_suite_ids_mode_passes_core_ids_through(self):
        ids = ["tests/test_a.py::TestA::test_one", "tests/test_b.py"]
        p = self.run_suite(*ids)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.calls(), [[self.tree, "<unset>", self.mast, *PYTEST, *ids]])

    def test_run_suite_ids_mode_after_a_leading_double_dash(self):
        ids = ["tests/test_a.py::TestA::test_one"]
        p = self.run_suite("--", *ids)                                     # the queue's `tests/run_suite.sh -- <ids>`
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.calls(), [[self.tree, "<unset>", self.mast, *PYTEST, *ids]])

    def test_run_suite_ids_mode_plugin_ids_absolute_and_rerun_by_the_queue(self):
        """The queue's way: FAILED / ERROR ids of a checkout's tests come out absolute; `rerun_argv` of the configured
        command appends them; the re-run sends each id back to its checkout (relative), core ids stay in the tree."""
        p = self.run_suite(FAKE_FAIL_IN=self.mast)
        ids = mergeq_patch.FAIL_RE.findall(p.stdout)
        self.assertEqual(ids, [f"{self.mast}/tests/test_x.py::T::test_y", f"{self.mast}/tests/test_z.py"])
        ids.append("tests/test_core.py::T::t")
        self.log.unlink()
        argv = mergeq_patch.rerun_argv(shlex.split(config.DEFAULTS["merge_suite"]["ccbridge"]), self.tree, ids)
        self.assertEqual(argv[:1], ["tests/run_suite.sh"])                  # the script survives the re-run argv
        p = self.run_suite(cmd=argv)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.calls(), [
            [self.tree, "<unset>", self.mast, *PYTEST, "tests/test_core.py::T::t"],
            [self.mast, self.tree, self.mast, *PYTEST, "tests/test_x.py::T::test_y", "tests/test_z.py"]])

    def test_run_suite_ids_mode_absolute_id_outside_the_checkouts_fails(self):
        p = self.run_suite("/nowhere/tests/test_q.py::t")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("CCBRIDGE_MAST_SRC", p.stderr)
        self.assertEqual(self.calls(), [])

    def test_run_suite_is_the_merge_suite_and_the_repos_check(self):
        cmd = config.DEFAULTS["merge_suite"]["ccbridge"]
        self.assertEqual(shlex.split(cmd)[0], "tests/run_suite.sh")
        p = self.run_suite(cmd=shlex.split(cmd))                           # the full run: `--` means no ids
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.calls()), 3)
        repos = json.loads((ROOT / "ccbridge" / "orchestrator_rules" / "repos.json").read_text())
        self.assertIn("tests/run_suite.sh", repos["ccbridge"]["check"])

    def test_run_suite_parallel_runner_defaults_to_core_tests_only(self):
        src = (ROOT / "tests" / "run_parallel.py").read_text()
        self.assertIn('paths = a.paths or ["tests"]', src)


if __name__ == "__main__":
    unittest.main()

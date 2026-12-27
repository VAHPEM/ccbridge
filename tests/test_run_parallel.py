"""tests/run_parallel.py, the stdlib parallel runner: each test runs it as a CLI (`--root` = a scratch suite) and
checks its exit code, its aggregated counts, its crash detection, its temp dirs, its serial phase and that units
really run at the same time (two tests that each wait for the other's marker)."""
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import run_parallel

RUNNER = Path(__file__).resolve().parent / "run_parallel.py"

PASSING = """
import unittest
class TestA(unittest.TestCase):
    def test_one(self): pass
    def test_two(self): pass
class TestB(unittest.TestCase):
    def test_three(self): pass
    @unittest.skip("not here")
    def test_skipped(self): pass
"""

FAILING = """
import unittest
class TestBad(unittest.TestCase):
    def test_ok(self): pass
    def test_fails(self): self.assertEqual(1, 2, "one is not two")
"""

ERRORING = """
import pytest
@pytest.fixture
def broken():
    raise RuntimeError("setup broke")
def test_errs(broken):
    pass
"""

CRASHING = """
import os
def test_dies():
    os._exit(3)
"""

QUITTING = """
import pytest
def test_quits():
    pytest.exit("gone", returncode=0)
def test_never_runs():
    pass
"""

TMPDIR_REPORT = """
import os, tempfile, unittest
class TestT{n}(unittest.TestCase):
    def test_tmp(self):
        with open(os.environ["REPORT_DIR"] + "/t{n}", "w") as f:
            f.write(tempfile.gettempdir())
"""

MEET = """
import os, time, unittest
from pathlib import Path
class TestMeet{me}(unittest.TestCase):
    def test_meet(self):
        d = Path(os.environ["REPORT_DIR"])
        (d / "{me}").write_text("here")
        deadline = time.monotonic() + 30
        while not (d / "{other}").exists():
            self.assertLess(time.monotonic(), deadline, "the other unit never ran beside this one")
            time.sleep(0.02)
"""


class RunParallelCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name).resolve()
        self.root = self.tmp / "suite"
        (self.root / "tests").mkdir(parents=True)
        self.report = self.tmp / "report"
        self.report.mkdir()
        self.times = self.tmp / "times.json"

    def tearDown(self):
        self._td.cleanup()

    def write(self, name, body):
        (self.root / "tests" / name).write_text(textwrap.dedent(body))

    def run_runner(self, *args):
        env = {"REPORT_DIR": str(self.report)}
        p = subprocess.run([sys.executable, str(RUNNER), "--root", str(self.root), "--times", str(self.times),
                            *args], capture_output=True, text=True, timeout=300, env=dict(os.environ, **env))
        return p.returncode, p.stdout + p.stderr

    def summary(self, out):
        m = re.search(r"^(\d+ passed.*) in [\d.]+s wall \((\d+) units\)$", out, re.M)
        self.assertIsNotNone(m, out)
        return m.group(1), int(m.group(2))


class TestRunParallel(RunParallelCase):
    def test_run_parallel_default_paths_core_tests_only(self):
        self.write("test_pass.py", PASSING)
        d = self.root / "plugins" / "p" / "tests"
        d.mkdir(parents=True)
        (d / "test_plug.py").write_text("def test_plugin_one():\n    pass\n")
        code, out = self.run_runner("-j", "2")                  # no PATH: core tests only (plugins: run_suite.sh)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.summary(out)[0], "3 passed, 1 skipped")

    def test_run_parallel_all_pass_exits_zero(self):
        self.write("test_pass.py", PASSING)
        code, out = self.run_runner("-j", "2", "tests")
        self.assertEqual(code, 0, out)
        counts, units = self.summary(out)
        self.assertEqual(counts, "3 passed, 1 skipped")
        self.assertEqual(units, 2)                       # one unit per class

    def test_run_parallel_failing_shard_exits_nonzero(self):
        self.write("test_pass.py", PASSING)
        self.write("test_fail.py", FAILING)
        self.write("test_err.py", ERRORING)
        code, out = self.run_runner("-j", "3", "tests")
        self.assertEqual(code, 1, out)
        self.assertIn("=== FAILURE: tests/test_fail.py::TestBad::test_fails", out)
        self.assertIn("one is not two", out)
        self.assertIn("=== ERROR: tests/test_err.py::test_errs", out)
        self.assertIn("setup broke", out)

    def test_run_parallel_counts_aggregated_across_units(self):
        self.write("test_pass.py", PASSING)
        self.write("test_fail.py", FAILING)
        self.write("test_err.py", ERRORING)
        code, out = self.run_runner("-j", "4", "tests")
        counts, units = self.summary(out)
        # TestA 2 + TestB 1 + TestBad 1 passed; TestB 1 skipped; TestBad 1 failed; test_err.py's fixture 1 error; 4 units
        self.assertEqual(counts, "4 passed, 1 failed, 1 errors, 1 skipped")
        self.assertEqual(units, 4)
        self.assertEqual(code, 1)

    def test_run_parallel_crashed_unit_exits_nonzero(self):
        self.write("test_pass.py", PASSING)
        self.write("test_crash.py", CRASHING)
        code, out = self.run_runner("-j", "2", "tests")
        self.assertEqual(code, 1, out)
        self.assertIn("CRASHED UNIT", out)
        self.assertIn("tests/test_crash.py", out)
        self.assertIn("1 crashed unit(s)", out)
        self.assertIn("3 passed", out)

    def test_run_parallel_unit_missing_tests_exits_nonzero(self):
        # pytest exits 0 but its report lacks tests the unit was given: counted as a crashed unit, never as a pass
        self.write("test_quit.py", QUITTING)
        code, out = self.run_runner("tests")
        self.assertEqual(code, 1, out)
        self.assertIn("missing from the report): tests/test_quit.py", out)

    def test_run_parallel_units_run_concurrently(self):
        self.write("test_meet_a.py", MEET.format(me="a", other="b"))
        self.write("test_meet_b.py", MEET.format(me="b", other="a"))
        code, out = self.run_runner("-j", "2", "tests")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.summary(out)[0], "2 passed")

    def test_run_parallel_each_unit_own_tmpdir(self):
        for n in range(3):
            self.write(f"test_tmp{n}.py", TMPDIR_REPORT.format(n=n))
        code, out = self.run_runner("-j", "3", "tests")
        self.assertEqual(code, 0, out)
        dirs = [(self.report / f"t{n}").read_text() for n in range(3)]
        self.assertEqual(len(set(dirs)), 3, dirs)
        self.assertNotIn(tempfile.gettempdir(), dirs)
        for d in dirs:
            self.assertFalse(Path(d).exists(), f"{d} left behind")

    def test_run_parallel_serial_unit_runs_alone_and_is_named(self):
        self.write("test_pass.py", PASSING)
        code, out = self.run_runner("-j", "2", "--serial", "tests/test_pass.py::TestB", "tests")
        self.assertEqual(code, 0, out)
        self.assertIn("1 unit(s) alone at the end", out)
        self.assertIn("ran alone after the parallel phase (--serial / SERIAL): tests/test_pass.py::TestB", out)

    def test_run_parallel_times_recorded_and_long_unit_split(self):
        self.write("test_pass.py", PASSING)
        code, out = self.run_runner("tests")
        self.assertEqual(code, 0, out)
        times = json.loads(self.times.read_text())
        self.assertIn("tests/test_pass.py::TestA", times)
        self.assertIn("tests/test_pass.py::TestA::test_one", times)
        times["tests/test_pass.py::TestA"] = 999            # TestA now looks slow: split into its 2 tests
        self.times.write_text(json.dumps(times))
        code, out = self.run_runner("tests")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.summary(out), ("3 passed, 1 skipped", 3))
        # the split class's time is now the sum of its tests' times, so it is grouped again next run
        self.assertLess(json.loads(self.times.read_text())["tests/test_pass.py::TestA"], 999)
        code, out = self.run_runner("tests")
        self.assertEqual(self.summary(out), ("3 passed, 1 skipped", 2))

    def test_run_parallel_a_bad_times_file_costs_the_order_only(self):
        """The code under test can write there, and what it leaves meets every later run: none may wait for it or end by it, and the run
        puts a good file in its place."""
        self.write("test_pass.py", PASSING)

        def text(s):
            return lambda: self.times.write_text(s)

        def folder():
            self.times.mkdir()
            (self.times / "kept").write_text("x")
        bad = {"a pipe": lambda: os.mkfifo(self.times), "a number too large for a float": text('{"x": 1' + "0" * 400 + "}"),
               "too deep": text("[" * 200000), "infinite": text('{"tests/test_pass.py": Infinity}'), "a list": text("[1]"),
               "not UTF-8": lambda: self.times.write_bytes(b"\xff\xfe{"), "a link to an endless file": lambda: self.times.symlink_to("/dev/zero"),
               "a folder": folder}
        for name, make in bad.items():
            with self.subTest(name):
                self.times.unlink(missing_ok=True)
                make()
                code, out = self.run_runner("--files", "tests")
                self.assertEqual((code, self.summary(out)[0]), (0, "3 passed, 1 skipped"), out)
                self.assertFalse(self.times.is_symlink())
                times = json.loads(self.times.read_text())
                self.assertIn("tests/test_pass.py", times)
                self.assertTrue(all(0 <= v < 1000 for v in times.values()), times)
        self.assertEqual([p.read_text() for p in self.times.parent.glob(self.times.name + ".*.aside/kept")], ["x"])     # moved, not deleted

    def test_run_parallel_too_large_a_times_file_is_not_read(self):
        self.times.write_text('{"tests/a.py": 1}')
        self.assertEqual(run_parallel.load_times(self.times), {"tests/a.py": 1.0})
        with mock.patch.object(run_parallel, "TIMES_LIMIT", 10):
            self.assertEqual(run_parallel.load_times(self.times), {})

    def test_run_parallel_starts_a_file_without_a_known_time_first(self):
        """It may be the longest; one that starts last bounds the run. Two of them: the one with more tests first."""
        ids = ["tests/a.py::t", "tests/b.py::t", "tests/new.py::t", "tests/big.py::t", "tests/big.py::u"]
        units = run_parallel.plan(ids, {"tests/a.py": 1.0, "tests/b.py": 300.0}, 30, files=True)
        self.assertEqual([u for u, _ in units], ["tests/big.py", "tests/new.py", "tests/b.py", "tests/a.py"])

    def test_run_parallel_pytest_args_pass_through(self):
        self.write("test_pass.py", PASSING)
        self.write("test_fail.py", FAILING)
        code, out = self.run_runner("tests", "--", "-k", "test_one or test_three")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.summary(out)[0], "2 passed")


if __name__ == "__main__":
    unittest.main()

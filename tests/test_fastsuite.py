# -*- coding: utf-8 -*-
"""tests/run_suite.sh in parallel (`CCBRIDGE_SUITE_JOBS`): the parts and their ids as the merge queue reads and re-runs
them, the number of processes, and that a Ctrl-C, a kill and the queue's stop end every process. Real pytest runs on a
scratch tree with two scratch plugin checkouts (each a few tiny files)."""
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ccbridge import jobs, mergeq_patch  # noqa: E402
from tests import run_parallel  # noqa: E402

GOOD = "import os\ndef test_good():\n    assert os.environ.get('CCBRIDGE_SRC', '') == {src!r}\n"
BAD = "def test_bad():\n    print('ERROR tests/other.py - not an id of this file')\n    assert 1 == 2\n"
BROKEN = "import pytest\n@pytest.fixture\ndef broken():\n    raise RuntimeError('x')\ndef test_errs(broken):\n    pass\n"
NOT_UTF8 = "import atexit, os\ndef test_bad():\n    atexit.register(os.write, 1, b'\\xff\\n')\n    assert 1 == 2\n"
STOPS = "import pytest\ndef test_bad():\n    print('FAILED tests/other.py')\n    assert 1 == 2\n" \
        "def test_stops():\n    pytest.exit('stop')\n"
SLOW = "import os, time\ndef test_slow():\n    open(os.environ['PIDS'], 'w').close()\n    time.sleep(2)\n"
CRASH = "import os\ndef test_dies():\n    os._exit(3)\n"
LONG = """import os, subprocess, sys, time
def test_long():
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], start_new_session=True)
    with open(os.environ["PIDS"], "a") as f:
        f.write("%d %d\\n" % (os.getpid(), p.pid))
    time.sleep(300)
"""
FILE_STATE = "SEEN = []\nclass TestA:\n    def test_a(self):\n        SEEN.append(1)\n" \
             "class TestB:\n    def test_b(self):\n        assert SEEN\n"


def alive(pid):
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


class TestFastSuite(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="ccb-fast-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.tree = self.tmp / "ccbridge"
        self.mast, self.tok = self.tmp / "ccbridge-mast", self.tmp / "ccbridge-tokaudit"
        (self.tree / "tests").mkdir(parents=True)
        for f in ("run_suite.sh", "sibling.sh", "run_parallel.py"):
            shutil.copy2(str(ROOT / "tests" / f), str(self.tree / "tests" / f))
        for name, d in (("mast", self.mast), ("tokaudit", self.tok)):
            (d / f"ccbridge_{name}").mkdir(parents=True)
            (d / f"ccbridge_{name}" / "__init__.py").write_text("")
            (d / "tests").mkdir()
            self.put(d, "test_plug.py", GOOD.format(src=str(self.tree)))
        self.put(self.tree, "test_core.py", GOOD.format(src=""))
        self.pids = self.tmp / "pids"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("CCBRIDGE_")}
        self.env.update(TMPDIR=str(self.tmp), PIDS=str(self.pids), CCBRIDGE_SUITE_JOBS="3",
                        CCBRIDGE_SUITE_TMP="shared", XDG_CACHE_HOME=str(self.tmp / "cache"),     # private: test_suite_tmp.py
                        PATH=os.path.dirname(sys.executable) + os.pathsep + self.env["PATH"])

    def put(self, root, name, text):
        (root / "tests" / name).write_text(text)

    def suite(self, *args, **env):
        p = subprocess.run(["tests/run_suite.sh", *args], cwd=self.tree, env=dict(self.env, **env), text=True,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
        return p.returncode, p.stdout, list(dict.fromkeys(mergeq_patch.FAIL_RE.findall(p.stdout)))

    def test_fastsuite_green_run_has_one_summary_per_part(self):
        rc, out, ids = self.suite("--")
        self.assertEqual((rc, ids), (0, []), out)
        self.assertEqual(out.count("== run_suite: "), 3, out)
        self.assertEqual(out.count("1 passed in "), 3, out)
        self.assertEqual(out.count("3 files at a time"), 3, out)

    def test_fastsuite_failing_ids_are_those_the_queue_can_run_again(self):
        self.put(self.tree, "test_bad.py", BAD)
        self.put(self.tree, "test_err.py", BROKEN)
        self.put(self.tree, "test_crash.py", CRASH)
        self.put(self.mast, "test_bad.py", BAD)
        rc, out, _ = self.suite("--")
        self.assertEqual(rc, 1, out)
        # the noise line a failing test printed is in its captured output, as with a plain pytest; no id line is
        lines = [ln for ln in out.splitlines() if ln.startswith(("FAILED ", "ERROR ")) and "not an id" not in ln]
        self.assertEqual(sorted(ln.split()[1] for ln in lines), sorted([
            "tests/test_bad.py::test_bad", "tests/test_err.py::test_errs", "tests/test_crash.py",
            f"{self.mast}/tests/test_bad.py::test_bad"]), out)
        again = [ln.split()[1] for ln in lines if "crash" not in ln]
        rc, out, ids = self.suite("--", *again)
        self.assertEqual(rc, 1, out)
        self.assertLessEqual(set(again), set(ids))
        self.assertNotIn("files at a time", out)                    # ids: one plain pytest session per part
        self.put(self.tree, "test_bad.py", GOOD.format(src=""))
        rc, out, _ = self.suite("--", "tests/test_bad.py::test_good")
        self.assertEqual(rc, 0, out)

    def test_fastsuite_ids_with_a_space_in_the_brackets_are_whole(self):
        self.put(self.tree, "test_spaced.py",
                 "import pytest\n"
                 "@pytest.mark.parametrize('case', ['unit stopped-on', 'x - y', '[a b]', 'x[0] is y', 'a] b'])\n"
                 "def test_spaced(case):\n    assert case == 'never'\n")
        want = ["tests/test_spaced.py::test_spaced[unit stopped-on]", "tests/test_spaced.py::test_spaced[x - y]",
                "tests/test_spaced.py::test_spaced[[a b]]", "tests/test_spaced.py::test_spaced[x[0] is y]",
                "tests/test_spaced.py::test_spaced[a] b]"]
        rc, out, ids = self.suite("--")
        self.assertEqual((rc, ids), (1, want), out)
        rc, out, ids = self.suite("--", *want)     # each id one argument: the re-run finds them
        self.assertEqual((rc, ids), (1, want), out)
        self.assertNotIn("not found", out)
        self.assertEqual(mergeq_patch.FAIL_RE.findall(f"ERROR [worker\nFAILED {want[0]}\n"), ["[worker", want[0]])

    def test_fastsuite_a_file_that_does_not_import_names_itself(self):
        self.put(self.mast, "test_noimport.py", "import no_such_module_here\n")
        rc, out, ids = self.suite()
        self.assertEqual((rc, ids), (1, [f"{self.mast}/tests/test_noimport.py"]), out)

    def test_fastsuite_output_that_is_not_utf8_hides_no_failure(self):
        self.put(self.tree, "test_bad.py", NOT_UTF8)
        rc, out, ids = self.suite()
        self.assertEqual((rc, ids), (1, ["tests/test_bad.py::test_bad"]), out)

    def test_fastsuite_a_crashed_plugin_file_names_no_relative_id(self):
        self.put(self.mast, "test_two.py", STOPS)
        rc, out, ids = self.suite()
        self.assertEqual(rc, 1, out)
        self.assertIn(f"{self.mast}/tests/test_two.py::test_bad", ids)
        self.assertEqual([i for i in ids if not i.startswith(f"{self.mast}/tests/")], [], out)

    def test_fastsuite_ids_quoted_in_a_message_are_not_reported(self):
        """A test on a scratch suite puts that suite's output in its message: the queue would run its ids again too."""
        quotes = ("import unittest\n\n\nclass TestQuotes(unittest.TestCase):\n    def test_quotes(self):\n"
                  "        out = '1 failed\\nFAILED tests/test_scratch.py::test_x - no\\nERROR tests/test_scratch.py'\n"
                  "        self.assertEqual(1, 0, out)\n")
        self.put(self.tree, "test_quotes.py", quotes)
        self.put(self.mast, "test_plugquotes.py", quotes)
        rc, out, ids = self.suite()
        self.assertEqual(rc, 1, out)
        self.assertIn("  FAILED tests/test_scratch.py::test_x - no", out)
        self.assertEqual(ids, ["tests/test_quotes.py::TestQuotes::test_quotes",
                               f"{self.mast}/tests/test_plugquotes.py::TestQuotes::test_quotes"])

    def test_fastsuite_a_unit_that_could_not_run_is_red_and_named(self):
        """A `run_unit` that raises costs its own unit only; a unit no worker came to is named too."""
        units = [(f"tests/test_{n}.py", [f"tests/test_{n}.py::test_x"]) for n in "abc"]

        def run_unit(uid, *_):
            if uid == "tests/test_a.py":
                raise OSError(28, "No space left on device")
            return dict(run_parallel.no_result(uid, ""), crashed=False, counts=dict(good, passed=1))
        good = dict.fromkeys(run_parallel.COUNTS, 0)
        with mock.patch.object(run_parallel, "run_unit", run_unit):
            results = run_parallel.run_all(units, 1, [], str(self.tmp))
        out = io.StringIO()
        self.assertEqual(run_parallel.summarize(results, 1.0, [], out=out), 1)
        self.assertEqual(mergeq_patch.FAIL_RE.findall(out.getvalue()), ["tests/test_a.py"])
        self.assertIn("2 passed, 1 crashed unit(s)", out.getvalue())
        self.assertIn("No space left on device", out.getvalue())
        with mock.patch.object(run_parallel, "slot", side_effect=OSError(24, "Too many open files")), \
                mock.patch.object(threading, "excepthook", lambda a: None):
            results = run_parallel.run_all(units, 2, [], str(self.tmp))
        out = io.StringIO()
        self.assertEqual(run_parallel.summarize(results, 1.0, [], out=out), 1)
        self.assertEqual(mergeq_patch.FAIL_RE.findall(out.getvalue()), [u for u, _ in units])

    def test_fastsuite_under_nohup_a_hang_up_does_not_end_the_run(self):
        self.put(self.tree, "test_slow.py", SLOW)
        p = subprocess.Popen(["nohup", "tests/run_suite.sh"], cwd=self.tree, env=self.env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(lambda: p.poll() is None and os.killpg(p.pid, signal.SIGKILL))
        end = time.monotonic() + 60
        while not self.pids.exists():
            self.assertLess(time.monotonic(), end, "the slow file never ran")
            time.sleep(0.05)
        os.killpg(p.pid, signal.SIGHUP)
        out = p.communicate(timeout=60)[0]
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("2 passed in ", out)

    def test_fastsuite_a_files_tests_stay_in_one_process(self):
        self.put(self.tree, "test_state.py", FILE_STATE)
        rc, out, _ = self.suite()
        self.assertEqual(rc, 0, out)

    def test_fastsuite_the_parts_share_the_slots(self):
        """Never more files at a time than CCBRIDGE_SUITE_JOBS, over all three parts, and that many are reached."""
        # each waits until three have begun (however late a pytest starts: with three slots they do), then stays long enough
        # for a fourth one, were it let in, to be seen beside it
        busy = "import os, time\ndef test_busy():\n    with open(os.environ['PIDS'], 'a') as f:\n" \
               "        f.write('+\\n')\n        f.flush()\n        end = time.monotonic() + 60\n" \
               "        while open(os.environ['PIDS']).read().count('+') < 3 and time.monotonic() < end:\n" \
               "            time.sleep(0.02)\n        time.sleep(0.4)\n        f.write('-\\n')\n"
        for root in (self.tree, self.mast, self.tok):
            for n in range(3):
                self.put(root, f"test_busy{n}.py", busy)
        rc, out, _ = self.suite()
        self.assertEqual(rc, 0, out)
        now = most = 0
        for mark in self.pids.read_text().split():
            now += 1 if mark == "+" else -1
            most = max(most, now)
        self.assertEqual((now, most), (0, 3))
        self.assertEqual(list(self.tmp.glob("ccb-suite-*")), [])

    def test_fastsuite_jobs_one_is_a_plain_pytest_and_bad_numbers_are_refused(self):
        rc, out, _ = self.suite(CCBRIDGE_SUITE_JOBS="1")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("workers", out)
        for bad in ("0", "x", "-2", "1.5"):
            rc, out, _ = self.suite(CCBRIDGE_SUITE_JOBS=bad)
            self.assertEqual((rc, out.count("\n")), (2, 1), out)
            self.assertIn("CCBRIDGE_SUITE_JOBS", out)

    def test_fastsuite_default_jobs_half_of_the_threads_at_most_16(self):
        fake = self.tmp / "bin"
        fake.mkdir()
        (fake / "getconf").write_text('#!/bin/sh\necho "$THREADS"\n')
        (fake / "python3").write_text('#!/bin/sh\necho "$@"\n')
        for f in fake.iterdir():
            f.chmod(0o755)
        self.env.pop("CCBRIDGE_SUITE_JOBS")
        for threads, n in (("64", 16), ("32", 16), ("10", 5), ("4", 2)):
            _, out, _ = self.suite(THREADS=threads, PATH=f"{fake}{os.pathsep}{self.env['PATH']}")
            self.assertEqual(out.count(f"--files -j {n} --pool "), 3, out)
        for threads in ("2", "1"):
            _, out, _ = self.suite(THREADS=threads, PATH=f"{fake}{os.pathsep}{self.env['PATH']}")
            self.assertEqual(out.count("-m pytest -q -p no:cacheprovider tests"), 3, out)

    def start_long(self):
        """The suite on two files that run for minutes, each with a detached child. -> (process, all their pids)."""
        for n in (1, 2):
            self.put(self.tree, f"test_long{n}.py", LONG)
        p = subprocess.Popen(["tests/run_suite.sh", "--"], cwd=self.tree, env=self.env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(lambda: p.poll() is None and os.killpg(p.pid, signal.SIGKILL))
        end = time.monotonic() + 60
        while not self.pids.exists() or len(self.pids.read_text().split()) < 4:
            self.assertLess(time.monotonic(), end, "the two files never ran side by side")
            time.sleep(0.05)
        return p, [int(x) for x in self.pids.read_text().split()]

    def gone(self, pids):
        end = time.monotonic() + 20
        while any(alive(x) for x in pids):
            self.assertLess(time.monotonic(), end, f"still running: {[x for x in pids if alive(x)]}")
            time.sleep(0.05)

    def stopped_by(self, how):
        p, pids = self.start_long()
        how(p)
        out = p.communicate(timeout=60)[0]
        self.assertEqual(p.returncode, 130, out)
        self.assertEqual(out.count("== run_suite: "), 1, out)           # no further part started
        self.gone(pids)
        self.assertEqual([*self.tmp.glob("ccb-par-*"), *self.tmp.glob("ccb-suite-*")], [])

    def test_fastsuite_ctrl_c_ends_every_process(self):
        self.stopped_by(lambda p: os.killpg(p.pid, signal.SIGINT))       # as a terminal does: the whole group

    def test_fastsuite_a_kill_of_the_script_ends_every_process(self):
        self.stopped_by(lambda p: os.kill(p.pid, signal.SIGTERM))

    def test_fastsuite_stop_at_any_moment_its_folder_is_made(self):
        """A stop between making the run's folder and knowing its name."""
        code = f"""import os, sys, tempfile
sys.path.insert(0, {str(ROOT / "tests")!r})
import run_parallel
make = tempfile.mkdtemp
def mkdtemp(**kw):
    d = make(**kw)
    os.kill(os.getpid(), int(sys.argv[1]))
    return d
tempfile.mkdtemp = mkdtemp
sys.exit(run_parallel.main(["--root", {str(self.tree)!r}]))"""
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            r = subprocess.run([sys.executable, "-c", code, str(int(sig))], env=self.env, capture_output=True, text=True, timeout=60)
            self.assertEqual((r.returncode, list(self.tmp.glob("ccb-par-*"))), (130, []), r.stdout + r.stderr)

    def test_fastsuite_the_queues_stop_ends_every_process(self):
        p, pids = self.start_long()
        wt = self.tmp / "q" / "wt"
        wt.mkdir(parents=True)
        mergeq_patch.suite_record(wt).write_text(json.dumps({"pid": p.pid, "start": jobs.proc_start(p.pid)}))
        self.assertTrue(mergeq_patch.kill_suite(wt))
        p.wait(timeout=30)
        self.gone(pids)


if __name__ == "__main__":
    unittest.main()

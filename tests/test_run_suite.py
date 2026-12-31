# -*- coding: utf-8 -*-
"""tests/run_suite.sh, the one suite runner (config `merge_suite`, repos.json's ccbridge `check`): no arguments ->
core `tests`, then each plugin checkout's tests against this tree (CCBRIDGE_SRC); a missing checkout -> non-zero and
one line; ids -> exactly those, plugin ids (printed absolute) back in their checkout; the merge queue's FAILED parse
and re-run argv work with it. A fake `python3` on PATH records argv / cwd / env: no real pytest runs here."""
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
import unittest
from pathlib import Path

import tmp_owner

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
        tmp = tmp_owner.TemporaryDirectory(prefix="ccbt-runsuite-")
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


class TestStops(RunSuiteBase):
    """A stop to the whole process group, as a terminal's Ctrl-C, at fixed moments: a stand-in for the program that runs just then
    sends it. Every run ends within seconds, by itself, with nothing of it running and its pool folder gone."""

    def setUp(self):
        super().setUp()
        self.pools = self.tmp / "pools"
        self.pools.mkdir()
        self.program("python3", f'echo "$*" >> "{self.log}"\nexec sleep 0.2')

    def program(self, name, text):
        (self.bin / name).write_text(f"#!/bin/bash\n{text}\n")
        os.chmod(self.bin / name, 0o755)

    def stopped(self, jobs="3", **env):
        """One run. -> (exit code, output, how often a stand-in of python3 ran)"""
        if self.log.exists():
            self.log.unlink()
        e = {k: v for k, v in os.environ.items() if not k.startswith("CCBRIDGE_")}
        e.update(PATH=f"{self.bin}{os.pathsep}{e['PATH']}", HOME=str(self.home), TMPDIR=str(self.pools),
                 XDG_CACHE_HOME=str(self.tmp / "cache"), CCBRIDGE_SUITE_JOBS=jobs, CCBRIDGE_SUITE_TMP="shared", **env)
        # started in the background, a shell's children ignore INT, and bash cannot trap that
        p = subprocess.Popen(["tests/run_suite.sh"], cwd=self.tree, env=e, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, start_new_session=True,
                             preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        try:
            out = p.communicate(timeout=8)[0].decode(errors="replace")
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            self.fail("the stopped suite goes on: " + p.communicate()[0].decode(errors="replace")[:300])
        end = time.monotonic() + 5
        while True:
            try:
                os.killpg(p.pid, 0)
            except (ProcessLookupError, PermissionError):       # macOS: PermissionError when only zombies are left
                break
            self.assertLess(time.monotonic(), end, "something of the suite still runs")
            time.sleep(0.02)
        self.assertEqual(os.listdir(str(self.pools)), [])
        return p.returncode, out, len(self.log.read_text().splitlines()) if self.log.exists() else 0

    def test_run_suite_stop_at_any_moment_before_anything_runs(self):
        for threads, sig, code in (("8", "INT", 130), ("8", "TERM", 130), ("8", "HUP", 130),
                                   ("2", "INT", 130), ("2", "TERM", -signal.SIGTERM), ("2", "HUP", -signal.SIGHUP)):
            with self.subTest(threads=threads, sig=sig):        # 2 threads: one pytest after the other
                self.program("getconf", f"trap '' {sig}\nkill -{sig} 0\necho {threads}")
                self.assertEqual(self.stopped(jobs=""), (code, "", 0))

    def test_run_suite_stop_at_any_moment_a_foreground_child_ends_as_if_nothing_had_been(self):
        """Without a trap bash then forgets an INT; on the base that `mkdir` came just before the traps, and the suite ran on."""
        for sig in ("INT", "TERM", "HUP"):
            self.program("mkdir", f"trap '' {sig}\nkill -{sig} 0\nexit 0")
            self.assertEqual(self.stopped(), (130, "", 0), sig)

    def test_run_suite_stop_at_any_moment_while_bash_waits_for_a_substitution(self):
        """The program has given its answer and closed its output, and has not ended yet: in a `$(...)` bash forgets an INT that comes
        then, though its trap is set. (A part may have started by then: the exit code decides.) Around these two a subshell
        dies of the INT, and bash notices that: so the script's text is read, too."""
        self.assertEqual(re.findall(r"(?m)^[^#\n]*\b\w+=\"?\$\((?!\().*", SCRIPT.read_text()), [])
        for name in ("dirname", "getconf"):     # dirname: the script's own folder, sibling.sh
            real = shutil.which(name)
            for sig in ("INT", "TERM", "HUP"):
                once = self.tmp / f"once.{name}.{sig}"
                answer = "echo 8" if name == "getconf" else f'{real} "$@"'
                with self.subTest(name=name, sig=sig):
                    self.program(name, f"""[ -e "{once}" ] && exec {real} "$@"
trap '' INT TERM HUP
: > "{once}"
{answer}
exec >&-
sleep 0.05
kill -{sig} 0""")
                    self.assertEqual(self.stopped(jobs="" if name == "getconf" else "3")[0], 130)
                    self.assertTrue(once.exists())
            (self.bin / name).unlink()

    def test_run_suite_stop_at_any_moment_pool_folder_made_and_its_name_not_read_yet(self):
        """The folder is there, the program that made it has not ended (and, `mktemp`, not said its name): the script knows it. The
        stand-in does not ignore the stop itself: the script must have seen to that, or the answer is lost with it."""
        for name in ("mkdir", "mktemp"):        # whichever makes it
            real = shutil.which(name)
            self.program(name, f"""case "$*" in *ccb-suite-*) ;; *) exec {real} "$@" ;; esac
answer=$({real} "$@") || exit
echo "made $answer" >> "{self.tmp}/made"
kill -$SIG 0
sleep 0.1
[ -z "$answer" ] || echo "$answer\"""")
        for sig in ("INT", "TERM", "HUP"):
            with self.subTest(sig=sig):
                self.assertEqual(self.stopped(SIG=sig), (130, "", 0))
        self.assertEqual(len((self.tmp / "made").read_text().splitlines()), 3)

    def test_run_suite_stop_at_any_moment_pool_folder_of_somebody_else_stays(self):
        """Somebody makes a folder of the chosen name just before the script does: another name, and that folder is not touched."""
        real, theirs = shutil.which("mkdir"), self.tmp / "theirs"
        for sig, ran in (("0", 3), ("INT", 0), ("TERM", 0)):
            with self.subTest(sig=sig):
                self.program("mkdir", f"""case "$*" in *ccb-suite-*) ;; *) exec {real} "$@" ;; esac
[ -e "{theirs}" ] && exec {real} "$@"
for d in "$@"; do :; done
{real} "$d" && : > "$d/keep" && echo "$d" > "{theirs}"
kill -{sig} 0
exec {real} "$@\"""")
                with self.assertRaisesRegex(AssertionError, "ccb-suite-"):      # `stopped` finds that one folder
                    self.stopped()
                folder = theirs.read_text().strip()
                self.assertEqual([str(p) for p in self.pools.glob("*")], [folder])
                self.assertEqual(os.listdir(folder), ["keep"])
                self.assertEqual(len(self.calls()), ran)
                shutil.rmtree(folder)
                theirs.unlink()

    def test_run_suite_stop_at_any_moment_while_the_parts_start(self):
        """The parts end in the moment of the stop: bash 5.3 forgets that one of them has, and a bare `wait` in the trap never ended
        (on the base 15 of 20 such runs)."""
        self.program("python3", 'case "$*" in *ccbridge-tokaudit*) kill -TERM 0 ;; esac\nexec sleep 30')
        for _ in range(8):
            self.assertEqual(self.stopped()[0], 130)

    def test_run_suite_stop_at_any_moment_a_part_just_forked_loses_it(self):
        self.program("python3", """trap '' TERM
case "$*" in *ccbridge-tokaudit*) kill -TERM 0 ;; esac
sleep 0.5
trap - TERM
exec sleep 30""")
        self.assertEqual(self.stopped()[0], 130)

    def test_run_suite_stop_at_any_moment_while_a_plugin_part_is_printed(self):
        for sig in ("INT", "TERM", "HUP"):
            self.program("cat", f"trap '' {sig}\nkill -{sig} 0\necho the text")
            code, out, ran = self.stopped()
            self.assertEqual((code, out.count("== run_suite: "), out.count("the text"), ran), (130, 2, 1, 3), out)

    def test_run_suite_stop_at_any_moment_during_the_cleaning_up(self):
        once, rm = self.tmp / "once", shutil.which("rm")
        for sig in ("INT", "TERM", "HUP"):
            self.program("rm", f'[ -e "{once}.{sig}" ] && exec {rm} "$@"\n: > "{once}.{sig}"\nkill -{sig} 0\nsleep 5')
            code, out, ran = self.stopped()
            self.assertEqual((code, out.count("== run_suite: "), ran), (130, 3, 3), out)

    def test_run_suite_stop_at_any_moment_one_after_the_other(self):
        """One job: the pytest that runs gets the stop itself, and none starts after it, also when it ends as if nothing had been."""
        for sig, code in (("INT", 130), ("TERM", -signal.SIGTERM), ("HUP", -signal.SIGHUP)):
            self.program("python3", f"echo x >> \"{self.log}\"\ntrap '' {sig}\nkill -{sig} 0\nexit 0")
            self.assertEqual(self.stopped(jobs="1")[0::2], (code, 1))


if __name__ == "__main__":
    unittest.main()

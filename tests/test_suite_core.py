# -*- coding: utf-8 -*-
"""tests/run_suite.sh and the Rust core: a whole run does `cargo test` of `core/` and fails when it fails or there is no cargo; a run
of ids does not. A fake cargo records its call; one case runs the real toolchain (skipped where there is none). python3 is the fake of
`test_run_suite`: no pytest runs here."""
import glob
import os
import pwd
import shutil
import signal
import subprocess
import time
import unittest
from pathlib import Path

import test_run_suite as base

ROOT = base.ROOT
REAL_RUSTUP = os.environ.get("RUSTUP_HOME") or os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".rustup")     # the tests have a HOME of their own
FAKE_CARGO = """#!/bin/sh
printf 'CARGO\\t%s\\t%s\\t%s\\n' "$(pwd -P)" "$*" "${PATH%%:*}" >> "$FAKE_LOG"
exit "${FAKE_CARGO_EXIT:-0}"
"""

# a cargo that runs long: it starts a test program in its foreground, as cargo does; both pids go to $MARK
SLOW_CARGO = """#!/bin/sh
sh -c 'echo "$1 $$" > "$MARK.new"; mv "$MARK.new" "$MARK"; exec sleep 30' sh $$
"""


# as cargo that keeps starting programs, at most 3 at a time
BUSY_CARGO = """#!/bin/sh
q=
while :; do
    sleep 30 &
    echo $! >> "$MARK.kids"
    q="$q $!"
    set -- $q
    if [ $# -gt 3 ]; then kill $1; wait $1; shift; q="$*"; : > "$MARK"; fi
    sleep 0.05
done
"""


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:        # Linux: a zombie that nobody has reaped yet runs no more
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


class CoreSuite(base.RunSuiteBase):
    def setUp(self):
        super().setUp()
        self.core = Path(self.tree) / "core"
        self.core.mkdir()
        (self.core / "Cargo.toml").write_text("[workspace]\n")
        (self.core / "rust-toolchain.toml").write_text('[toolchain]\nchannel = "pinned"\n')
        self.chain = self.home / ".rustup" / "toolchains" / "pinned-x86_64-test" / "bin"

    def cargo(self, folder):
        folder.mkdir(parents=True)
        (folder / "cargo").write_text(FAKE_CARGO)
        os.chmod(str(folder / "cargo"), 0o755)

    def run_core(self, *args, **env):
        env.setdefault("RUSTUP_HOME", str(self.home / ".rustup"))
        return self.run_suite(*args, **env)

    def cargo_calls(self):
        return [ln.split("\t")[1:] for ln in self.log.read_text().splitlines() if ln.startswith("CARGO\t")] if self.log.exists() else []

    def expected(self, folder):
        return [[str(self.core), "test --locked --offline", str(folder)]]

    def test_suite_core_runs_the_pinned_toolchain_once_locked_and_offline(self):
        self.cargo(self.chain)
        self.cargo(self.bin / "other")
        p = self.run_core()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.cargo_calls(), self.expected(self.chain))

    def test_suite_core_failing_cargo_fails_the_run_and_pytest_still_runs(self):
        self.cargo(self.chain)
        for jobs in ("1", "2"):                 # one after the other, and side by side
            self.log.write_text("")
            e = {"FAKE_CARGO_EXIT": "101", "CCBRIDGE_SUITE_JOBS": jobs, "RUSTUP_HOME": str(self.home / ".rustup")}
            p = self.run_with(e)
            self.assertNotEqual(p.returncode, 0, jobs + p.stdout + p.stderr)
            self.assertEqual(len(self.cargo_calls()), 1, jobs)
            self.assertEqual(self.log.read_text().count("CALL\t"), 3, jobs)      # parts side by side interleave their lines

    def run_with(self, env):
        jobs = env.pop("CCBRIDGE_SUITE_JOBS")
        cmd = ["/bin/bash", "-c", f'CCBRIDGE_SUITE_JOBS={jobs} exec "$0"', str(base.SCRIPT)]
        return self.run_suite(cmd=cmd, **env)

    def test_suite_core_without_a_toolchain_the_cargo_of_path(self):
        self.cargo(self.bin / "other")
        p = self.run_core(cmd=["/bin/bash", "-c", f'PATH="{self.bin / "other"}:$PATH" exec "$0"', str(base.SCRIPT)])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.cargo_calls(), self.expected(self.bin / "other"))

    @unittest.skipIf(shutil.which("cargo", path="/usr/bin:/bin"), "a system cargo is there")
    def test_suite_core_no_cargo_is_a_failure(self):
        p = self.run_core(cmd=["/bin/bash", "-c", f'PATH="{self.bin}:/usr/bin:/bin" exec "$0"', str(base.SCRIPT)])
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("no cargo for core/", p.stderr)

    def test_suite_core_ids_do_not_run_cargo(self):
        self.cargo(self.chain)
        p = self.run_core("tests/test_x.py::t", FAKE_CARGO_EXIT="1")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.cargo_calls(), [])

    def test_suite_core_a_stop_ends_cargo(self):
        self.cargo(self.chain)
        (self.chain / "cargo").write_text(SLOW_CARGO)
        for jobs, sig, group in (("3", signal.SIGINT, True), ("3", signal.SIGTERM, True), ("3", signal.SIGTERM, False),
                                 ("1", signal.SIGINT, True), ("1", signal.SIGTERM, True)):
            with self.subTest(jobs=jobs, sig=sig, group=group):
                self.stop_cargo(jobs, sig, group)

    def test_suite_core_a_stop_ends_what_cargo_starts_meanwhile(self):
        self.cargo(self.chain)
        (self.chain / "cargo").write_text(BUSY_CARGO)
        slow = self.bin / "pgrep"       # a slow listing: cargo has time to start a program after its own line was read
        slow.write_text('#!/bin/sh\n"%s" "$@"\ncode=$?\nsleep 0.3\nexit $code\n' % shutil.which("pgrep"))
        os.chmod(str(slow), 0o755)
        self.stop_cargo("3", signal.SIGINT, True, lambda mark: Path(str(mark) + ".kids"))

    def stop_cargo(self, jobs, sig, group, pid_file=lambda mark: mark):
        mark = self.tmp / "mark"
        if mark.exists():
            mark.unlink()
        e = {k: v for k, v in os.environ.items() if not k.startswith("CCBRIDGE_")}
        e.update(PATH=f"{self.bin}{os.pathsep}{e['PATH']}", HOME=str(self.home), RUSTUP_HOME=str(self.home / ".rustup"),
                 MARK=str(mark), FAKE_LOG=str(self.log), CCBRIDGE_SUITE_JOBS=jobs, CCBRIDGE_SUITE_TMP="shared")
        p = subprocess.Popen([str(base.SCRIPT)], cwd=self.tree, env=e, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True,
                             preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        try:
            end = time.monotonic() + 10
            while not mark.exists():
                self.assertLess(time.monotonic(), end, "cargo was never started")
                time.sleep(0.02)
            (os.killpg if group else os.kill)(p.pid, sig)
            p.wait(timeout=8)           # fails: the run goes on
            pids = [int(x) for x in pid_file(mark).read_text().split()]
            end = time.monotonic() + 5
            while any(alive(x) for x in pids):
                self.assertLess(time.monotonic(), end, "cargo or its test program still runs")
                time.sleep(0.02)
            self.assertFalse(self.log.exists(), "a further part ran")
        finally:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            p.wait()

    @unittest.skipUnless(glob.glob(os.path.join(REAL_RUSTUP, "toolchains", "stable-*", "bin", "cargo")), "no rustup stable toolchain")
    def test_suite_core_real_cargo_passes_and_a_broken_rust_test_fails(self):
        shutil.rmtree(str(self.core))
        shutil.copytree(str(ROOT / "core"), str(self.core), ignore=shutil.ignore_patterns("target"))
        env = {"RUSTUP_HOME": REAL_RUSTUP, "CARGO_HOME": str(self.tmp / "cargo-home")}
        p = self.run_suite(**env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("version_line_names_the_program ... ok", p.stdout)
        main = self.core / "crates" / "factoryd" / "src" / "main.rs"
        main.write_text(main.read_text().replace('"factoryd "', '"wrong "'))
        p = self.run_suite(**env)
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("test result: FAILED", p.stdout)


if __name__ == "__main__":
    unittest.main()

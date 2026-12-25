# -*- coding: utf-8 -*-
"""Linux: the sweep after a job never kills a program the user opened in the job's folder (a terminal, an editor):
such an orphan has an environment without the job's kill tag. Fake `ps` and /proc; macOS keeps the directory rule."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ccbridge import jobkill, jobs, jobstray, procenv, proctree  # noqa: E402

START = "Sat Dec 19 10:00:00 2026"
SINCE = jobstray.epoch(START)
TAG, OTHER_TAG = "ab" * 16, "cd" * 16
VAR = proctree.TAG_VAR
MANAGER, PID = 1000, 50


def stat(pid, env_start, env_end, state="S", flags=0x400000):
    """/proc/<pid>/stat: 52 fields, the 50th and 51st say where the environment lies."""
    return f"{pid} (a) b) {state} 1 1 1 0 -1 {flags} " + "0 " * 40 + f"{env_start} {env_end} 0\n"


class TestLinuxSweepSpares(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.proc, self.repo = self.tmp / "proc", self.tmp / "repo"
        self.proc.mkdir()
        (self.repo / "src").mkdir(parents=True)
        self.patch(proctree, "PROC", str(self.proc))
        self.patch(jobs, "active_jobs", lambda: [])
        self.patch(subprocess, "run", self.run_ps)
        self.patch(proctree, "steady", lambda run: (run(), " ".join))
        self.patch(sys, "platform", "linux")
        self.rows = {}
        self.process(1, 0, "/sbin/init", "/")
        self.process(MANAGER, 1, "/usr/lib/systemd/systemd --user", "/", "HOME=/h")

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def process(self, pid, ppid, cmd, cwd, *env):
        self.rows[pid] = (ppid, cmd)
        d = self.proc / str(pid)
        d.mkdir(exist_ok=True)
        (d / "status").write_text(f"State:\tS (sleeping)\nTgid:\t{pid}\nUid:\t{os.getuid()}\t{os.getuid()}\n")
        (d / "environ").write_bytes(b"".join(x.encode() + b"\0" for x in env))
        (d / "stat").write_text(stat(pid, 4096, 4096 + (d / "environ").stat().st_size))
        if not (d / "cwd").is_symlink():
            (d / "cwd").symlink_to(cwd)

    def run_ps(self, argv, **k):
        out = ""
        if argv[0] == "lsof":                                        # macOS
            out = "".join(f"p{p}\nn{os.readlink(self.proc / str(p) / 'cwd')}\n" for p in self.rows)
        else:
            uid = f"{os.getuid()} " if any("uid=" in a and "ppid=,stat=,lstart" in a for a in argv) else ""
            for p, (pp, cmd) in self.rows.items():
                out += f"{p} {uid}{pp} S {START} {cmd}\n" if uid else f"{p} {pp} {p} {START} {cmd}\n"
        return subprocess.CompletedProcess(argv, 0, out, "")

    def strays(self, tag=TAG):
        kill, listed = jobstray.strays([str(self.repo)], SINCE, (), tag)
        return set(kill), {p for p, _, _ in listed}

    def unreadable(self, error):
        def opens(path, *a, **k):
            if str(path) == f"{self.proc}/{PID}/environ":
                raise error
            return open(path, *a, **k)
        return mock.patch.object(procenv, "open", opens, create=True)

    def test_untagged_with_an_environment(self):
        for parent in (1, MANAGER):
            for cwd in (self.repo, self.repo / "src"):
                for tag in (TAG, None):                              # None: a job without a kill tag
                    with self.subTest(parent=parent, cwd=cwd.name, tag=tag):
                        self.process(PID, parent, "/opt/editor .", cwd, "HOME=/h", "DISPLAY=:0")
                        self.assertEqual(self.strays(tag), (set(), {PID}))

    def test_a_program_of_the_system_is_not_listed_either(self):
        self.process(PID, MANAGER, "/usr/bin/qterminal", self.repo, "HOME=/h")
        self.assertEqual(self.strays(), (set(), set()), "listed by the same rules as the others")

    def sweep(self):
        seen, meta = jobkill.Seen(), {"kill_tag": TAG, "cwd": str(self.repo)}
        seen.dirs, seen.since = (str(self.repo),), SINCE
        saved = []
        job = mock.Mock(id="J", meta=meta, update=lambda **k: saved.append(k))
        with mock.patch.object(proctree, "kill_found", return_value=[]), mock.patch.object(jobkill, "log"):
            return jobkill.sweep(job, seen), saved

    def test_sweep_names_spared_program_of_the_system_in_the_log_only(self):
        self.process(PID, 1, "/usr/bin/python3 server.py", self.repo, "PATH=/usr/bin:/bin")
        self.process(PID + 1, 1, "/usr/bin/elsewhere", self.tmp, "HOME=/h")
        lines, saved = self.sweep()
        left = [x for x in lines if "LEFT" in x]
        self.assertEqual(len(left), 1, lines)
        self.assertIn(f"LEFT pid {PID} ", left[0])
        self.assertIn("/usr/bin/python3 server.py", left[0])
        self.assertNotIn("no process of the job left", "\n".join(lines))
        self.assertEqual(saved, [], "not in the job's meta: doctor and the board stay quiet")

    def test_sweep_names_spared_and_keeps_the_line_without_one(self):
        line = "kill sweep (job ended): no process of the job left"
        self.process(PID, 1, "/opt/daemon", self.tmp, "HOME=/h")               # listed, never in the job's dir
        self.assertEqual(self.sweep()[0][0], line)
        del self.rows[PID]
        self.assertEqual(self.sweep()[0], [line])

    def test_sweep_names_spared_not_on_macos(self):
        self.patch(sys, "platform", "darwin")
        self.process(PID, 1, "/opt/daemon", self.tmp, "HOME=/h")
        self.assertEqual(self.sweep()[0][0], "kill sweep (job ended): no process of the job left")

    def test_sweep_names_spared_listed_one_once(self):
        self.process(PID, 1, "/opt/daemon", self.repo, "HOME=/h")
        lines, saved = self.sweep()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn(f"LEFT pid {PID} ", lines[0])
        self.assertEqual([x[0] for x in saved[0]["stray"]], [PID])

    def test_empty_environment(self):
        for parent in (1, MANAGER):
            with self.subTest(parent=parent):
                self.process(PID, parent, "/opt/daemon", self.repo)
                self.assertEqual(self.strays(), ({PID}, set()))

    def test_linux_mid_exec_is_not_killed(self):
        self.process(PID, 1, "/opt/editor", self.repo)
        (self.proc / str(PID) / "stat").write_text(stat(PID, 0, 0))            # the kernel has not recorded it yet
        self.assertEqual(self.strays(), (set(), {PID}))

    def test_unreadable_environment(self):
        self.process(PID, 1, "/opt/daemon", self.repo)
        for error in (PermissionError(13, "denied"), OSError(5, "input/output error"), FileNotFoundError(2, "gone")):
            with self.subTest(error), self.unreadable(error):
                self.assertEqual(self.strays(), (set(), {PID}))

    def test_an_environment_the_program_wrote_over(self):
        self.process(PID, 1, "/opt/daemon", self.repo)
        (self.proc / str(PID) / "environ").write_bytes(b"\0" * 40)
        self.assertEqual(self.strays(), (set(), {PID}))

    def test_this_jobs_tag(self):
        self.process(PID, 1, "/opt/daemon", self.repo, "HOME=/h", f"{VAR}={OTHER_TAG},{TAG}")
        self.assertEqual(self.strays(), ({PID}, set()))
        self.process(PID, 1, "/opt/daemon", self.repo, "HOME=/h", f"{VAR}={OTHER_TAG}")
        self.assertEqual(self.strays(), (set(), set()), "another job's: neither killed nor listed, as before")

    def test_read_only_for_what_the_rule_would_kill(self):
        self.process(PID, 1, "/opt/daemon", self.repo)
        self.process(PID + 1, 1, "/opt/elsewhere", self.tmp, "HOME=/h")
        with mock.patch.object(procenv, "whole", side_effect=procenv.whole) as read:
            self.assertEqual(self.strays(), ({PID}, {PID + 1}))
        self.assertEqual([c[0][0] for c in read.call_args_list], [PID])

    def test_the_log_does_not_say_outside_its_dir(self):
        listed = [(PID, START, "/opt/editor .")]
        self.process(PID, 1, "/opt/editor .", self.repo, "HOME=/h")
        self.assertNotIn("outside its dir", jobkill._left_lines(listed, TAG, "J", "job ended")[0])
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertIn("while the job ran, outside its dir, not killed;",
                          jobkill._left_lines(listed, TAG, "J", "job ended")[0])

    def test_macos_unchanged(self):
        self.patch(sys, "platform", "darwin")
        self.process(PID, 1, "/opt/editor .", self.repo, "HOME=/h")
        self.process(PID + 1, MANAGER, "/opt/other", self.repo, "HOME=/h")
        with mock.patch.object(procenv, "whole", side_effect=AssertionError("not asked on macOS")):
            self.assertEqual(self.strays(), ({PID}, set()))


if __name__ == "__main__":
    unittest.main()

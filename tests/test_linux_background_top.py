# -*- coding: utf-8 -*-
"""Which detached process tree Stop all and pause take on Linux, and which orphans a job's sweep sees there. An orphan
is adopted by pid 1 or by the user's own `systemd --user`, which is also the parent of the whole login session. Fake
process tables; the same tables on macOS keep what they gave."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ccbridge import jobstray, procenv, proctree, stopall_bg  # noqa: E402

START = "Sat Dec 19 10:00:00 2026"
TAG = f"{proctree.TAG_VAR}={'ab' * 16}"
MANAGER, OTHERS = 1000, 2000                    # `systemd --user` of this user, of another one
SESSION = {                                     # pid: (ppid, command, kill tag or "")
    1: (0, "/sbin/init splash", ""),
    MANAGER: (1, "/usr/lib/systemd/systemd --user", ""),
    1001: (MANAGER, "(sd-pam)", ""),
    1002: (MANAGER, "/usr/lib/firefox/firefox", ""),
    1003: (1002, "/usr/lib/firefox/firefox -contentproc", ""),
    1004: (MANAGER, "/usr/bin/qterminal", ""),
    1005: (1004, "/usr/bin/zsh", ""),
}
WORK = {50: (1, "/bin/bash -c python3 train.py", TAG), 51: (50, "python3 train.py", TAG)}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proc = Path(tmp.name)
        self.patch(proctree, "PROC", str(self.proc))
        osl = stopall_bg.OS()
        self.patch(osl, "procargs", lambda pid: (["x"], {}))
        self.patch(osl, "files", lambda pid: {})
        self.patch(stopall_bg, "osl", osl)
        self.uid(MANAGER, os.getuid())
        self.uid(OTHERS, os.getuid() + 1)

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def uid(self, pid, uid):
        (self.proc / str(pid)).mkdir(exist_ok=True)
        (self.proc / str(pid) / "status").write_text(f"Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")

    def on(self, platform):
        return mock.patch.object(sys, "platform", platform)

    def found(self, procs, platform="linux"):
        """-> {top: the pids of its tree} of what Stop all would stop."""
        procs = {**SESSION, **procs}
        plain = {p: (pp, p, START, cmd) for p, (pp, cmd, _) in procs.items()}
        table = {p: (pp, p, START, f"{cmd} HOME=/h {tag}".rstrip()) for p, (pp, cmd, tag) in procs.items()}
        with self.on(platform):
            return {x["pid"]: {p for p, _ in x["tree"]} for x in stopall_bg.find_procs(table, plain)}


class TestStopAll(Base):
    def test_orphan_under_pid_1(self):
        for platform in ("linux", "darwin"):
            with self.subTest(platform):
                self.assertEqual(self.found(WORK, platform), {50: {50, 51}})

    def test_orphan_under_the_session_manager(self):
        work = {**WORK, 50: (MANAGER, WORK[50][1], TAG)}
        self.assertEqual(self.found(work), {50: {50, 51}})
        self.assertEqual(self.found(work, "darwin"), {MANAGER: (set(SESSION) | {50, 51}) - {1}}, "macOS: as before")

    def test_every_way_the_manager_is_written(self):
        for cmd in ("/lib/systemd/systemd --user", "systemd --user --deserialize=33",
                    "/usr/lib/systemd/systemd --switched-root --user"):
            with self.subTest(cmd):
                self.assertEqual(self.found({50: (MANAGER, "a", TAG), MANAGER: (1, cmd, "")}), {50: {50}})

    def test_untagged_child_of_the_top_is_in_its_tree(self):
        self.assertEqual(self.found({50: (MANAGER, "a", TAG), 51: (50, "b", "")}), {50: {50, 51}})

    def test_tagged_under_an_untagged_parent(self):
        """The parent: the user's terminal, a shell, an orphan of its own, or only something like a manager."""
        for parent, rows in ((1004, {}), (1005, {}), (60, {60: (1, "/usr/bin/tmux", "")}),
                             (OTHERS, {OTHERS: (1, "/usr/lib/systemd/systemd --user", "")}),
                             (1004, {1004: (MANAGER, "/usr/lib/systemd/systemd --user", "")}),
                             (60, {60: (1, "vim systemd --user", "")}),
                             (60, {60: (1, "/usr/lib/systemd/systemd", "")})):
            with self.subTest(parent=parent, rows=rows):
                self.assertEqual(self.found({**WORK, 50: (parent, "a", TAG), **rows}), {})

    def test_the_same_on_macos_takes_the_untagged_top(self):
        self.assertEqual(self.found({50: (60, "a", TAG), 60: (1, "/bin/zsh -c x", "")}, "darwin"), {60: {50, 60}})

    def test_a_gap_in_the_chain_stops_the_climb(self):
        """sudo drops the tag: what runs under it is not a top, the tagged starter above it is."""
        procs = {50: (1, "sh", TAG), 51: (50, "sudo x", ""), 52: (51, "x", TAG)}
        self.assertEqual(self.found(procs), {50: {50, 51, 52}})

    def test_the_manager_is_never_work_even_with_a_tag(self):
        self.assertEqual(self.found({MANAGER: (1, SESSION[MANAGER][1], TAG)}), {})
        self.assertEqual(self.found({MANAGER: (1, SESSION[MANAGER][1], TAG), 50: (MANAGER, "a", TAG)}), {50: {50}})

    def test_ccbridges_own(self):
        for parent in (1, MANAGER):
            for own in ("/usr/bin/python3 -m ccbridge.ptyhost /x", "/usr/bin/python3 -m ccbridge _runner /j",
                        "/usr/bin/python3 /home/ve/ccbridge/bin/ccbridge serve"):
                for tag in (TAG, ""):
                    for platform in ("linux", "darwin"):
                        with self.subTest(own, parent=parent, tag=bool(tag), platform=platform):
                            procs = {60: (parent, own, tag), 61: (60, "node x", TAG), 62: (61, "/bin/bash", TAG)}
                            self.assertEqual(self.found(procs, platform), {})

    def test_this_process(self):
        self.assertEqual(self.found({os.getpid(): (1, "x", TAG), 49: (os.getpid(), "y", TAG)}), {})


class TestOrphans(Base):
    def orphans(self, platform):
        rows = {**SESSION, 50: (1, "/opt/a", ""), 51: (MANAGER, "/opt/b", ""), 52: (51, "/opt/c", ""),
                OTHERS: (1, "/usr/lib/systemd/systemd --user", ""), 53: (OTHERS, "/opt/d", "")}
        out = "".join(f"{p} {os.getuid()} {pp} S {START} {cmd}\n" for p, (pp, cmd, _) in rows.items())
        done = subprocess.CompletedProcess([], 0, out, "")
        with self.on(platform), mock.patch.object(proctree, "steady", lambda run: (done, " ".join)):
            return {p for p, _, _ in jobstray.orphans(0)}

    def test_orphans_of_both_adopters(self):
        self.assertEqual(self.orphans("linux"), {50, OTHERS, 51, 1001, 1002, 1004})
        self.assertEqual(self.orphans("darwin"), {50, OTHERS, MANAGER}, "macOS: as before")

    def test_a_manager_whose_owner_cannot_be_read(self):
        (self.proc / str(MANAGER) / "status").unlink()
        table = {p: (pp, cmd) for p, (pp, cmd, _) in SESSION.items()}
        with self.on("linux"):
            self.assertEqual(procenv.adopters(table), {1})


if __name__ == "__main__":
    unittest.main()

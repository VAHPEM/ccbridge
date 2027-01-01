# -*- coding: utf-8 -*-
"""Where a demonstration's copy and build lie (`demo_room`): a folder on the disk, gone after every end, holding every
file the repository tracks. Demos run for real through /bin/sh. Every test name contains `dr`."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_loop import ReviewBase, finding  # noqa: E402
from test_review import TaskBase  # noqa: E402

from ccbridge import config, ledgerio, testenv  # noqa: E402

SKILL = ".claude/skills/x/SKILL.md"


def git(tree, *args):
    subprocess.run(["git", "-C", str(tree), "-c", "user.name=t", "-c", "user.email=t@localhost", *args], check=True,
                   capture_output=True)


def put(tree, name, text="x\n"):
    p = Path(tree) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


class TestTracked(ReviewBase):
    def test_dr_every_tracked_file_is_in_both_copies(self):
        """Tracked files below .claude (and a tracked target/) are there; the worker's wiring and a build are not."""
        seen = self.tmp / "seen.txt"
        demo = ("#!/bin/sh\nr=yes\n"
                f'for f in {SKILL} .claude/agent.md target/kept.txt; do [ -f "$1/$f" ] || r="no $f"; done\n'
                'for f in .claude/beacon .mcp.json target/built.o; do [ ! -e "$1/$f" ] || r="has $f"; done\n'
                f'echo "$r" >> "{seen}"\n[ "$r" = yes ] && echo "DEFECT: $r"\nexit 0\n')
        impl, rev = self.reviewed([finding("F1")], demos={"F1": demo})
        wd = Path(impl.data["workdir"])
        for name in (SKILL, ".claude/agent.md", "target/kept.txt"):
            put(wd, name)
        git(wd, "add", "-f", SKILL, ".claude/agent.md", "target/kept.txt")
        git(wd, "commit", "-qm", "files")
        for name in (".claude/beacon", ".mcp.json", "target/built.o"):
            put(wd, name)
        p = self.apply(impl, rev)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("F1: DEFECT -> P2", p.stdout)
        runs = seen.read_text().splitlines()            # `review apply` and the check's own run
        self.assertGreaterEqual(len(runs), 2)
        self.assertEqual(set(runs), {"yes"})


class TestRoom(TaskBase):
    def setUp(self):
        super().setUp()
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.td = Path(td.name)
        self.tree = self.td / "tree"
        put(self.tree, "a.txt")
        self.room = config.home() / "demo"

    def demo(self, body):
        d = self.td / "F1_demo.sh"
        d.write_text("#!/bin/sh\n" + body + "\n")
        d.chmod(0o755)
        return str(d)

    def run_demo(self, body):
        from ccbridge.demo_room import run_demo
        return run_demo(self.demo(body), str(self.tree))

    def left(self):
        return list(self.room.iterdir()) if self.room.exists() else []

    def test_dr_copy_and_temporary_files_lie_in_the_state_folder(self):
        seen = self.td / "where"
        with mock.patch.dict(os.environ, CARGO_TARGET_DIR="/nowhere"):
            got = self.run_demo(f'printf "%s\\n%s\\n[%s]\\n" "$1" "$TMPDIR" "$CARGO_TARGET_DIR" > "{seen}"\necho FIXED')
        self.assertEqual(got[0], "fixed", got)
        copy, tmp, cargo = seen.read_text().splitlines()
        self.assertTrue(copy.startswith(str(self.room) + os.sep), copy)
        self.assertTrue(tmp.startswith(str(self.room) + os.sep), tmp)
        self.assertEqual(cargo, "[]")
        self.assertFalse(os.path.exists(copy))
        self.assertEqual(self.left(), [])

    def test_dr_nothing_is_left_after_a_time_out_a_kill_or_read_only_files(self):
        from ccbridge import demo_room
        ro = 'mkdir "$TMPDIR/ro" && touch "$TMPDIR/ro/f" && chmod -R a-w "$TMPDIR/ro"'
        self.assertEqual(self.run_demo(ro + "\necho FIXED")[0], "fixed")
        self.assertEqual(self.left(), [])
        self.assertEqual(self.run_demo(ro + "\nkill -9 $PPID; sleep 1")[0], "undecided")
        self.assertEqual(self.left(), [])
        with mock.patch.object(demo_room, "DEMO_TIMEOUT", 2):
            self.assertEqual(self.run_demo(ro + "\nsleep 30")[0], "undecided")
        self.assertEqual(self.left(), [])

    def test_dr_the_check_runs_in_the_room_too(self):
        from ccbridge.orch_review import verify_cmd
        seen = self.td / "where"
        cmd = verify_cmd(self.demo(f'echo "$1" > "{seen}"\necho FIXED'), [])
        r = ledgerio.run_check(cmd, str(self.tree), 60)
        self.assertEqual(r["exit"], 0, r)
        self.assertTrue(seen.read_text().startswith(str(self.room) + os.sep), seen.read_text())
        self.assertEqual(self.left(), [])

    def test_dr_a_socket_fits_below_the_temporary_folder(self):
        """A home as long as an ordinary one: a demonstration's server can still bind below `mktemp -d`."""
        td = tempfile.TemporaryDirectory(dir="/tmp")      # not $TMPDIR: the length of the home has to be known
        self.addCleanup(td.cleanup)
        bind = 'import socket, sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1])'
        body = (f'd=$(mktemp -d) && mkdir "$d/run" && "{sys.executable}" -c "{bind}" "$d/run/term.sock" || exit 2\n'
                'echo FIXED')
        with mock.patch.dict(os.environ, CCBRIDGE_HOME=td.name + "/.ccbridge"):
            got = self.run_demo(body)
        self.assertEqual(got[0], "fixed", got)

    def test_dr_cleanup_removes_what_a_killed_owner_left(self):
        gone = self.room / "demo-999999999-1-abc"
        put(gone, "c/big.o")
        os.chmod(gone / "c", 0o500)
        p = subprocess.Popen(["sleep", "30"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        live = self.room / f"d-{p.pid}-{testenv.started(p.pid)}-abc"
        live.mkdir()
        said = testenv.cleanup()
        self.assertTrue(any(gone.name in x and "demonstration folder" in x for x in said), said)
        self.assertEqual(self.left(), [live])


if __name__ == "__main__":
    unittest.main()

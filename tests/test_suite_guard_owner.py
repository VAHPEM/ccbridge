# -*- coding: utf-8 -*-
"""The Terminal guard blames only the suite (`term_guard.Watch`, wired in conftest.py): what a process outside this run
writes into the real `~/.ccbridge/term` (sessions.json, sessions.lock, pane dirs) is one line at the end; what a process
of the run writes there fails one test, once, by name. Whole inner pytest runs with the suite's own conftest over a
made-up "real home" (`term_guard.real_homes`, `termsess.OWN_HOME`); the user's own folder is never named."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

import pytest

import leftovers
import term_guard
from term_helpers import ROOT

from ccbridge import config, proctree, termlaunch, termsess

TESTS = ROOT / "tests"
# what ccbridge does when a Terminal tab is opened, in the stand-in home argv[1] (its refusal in the suite is off: a
# process that lost the suite's variables); "orphan": after a double fork
WRITER = r"""
import os, sys, time
if sys.argv[2:] == ["orphan"]:
    parent = os.getppid()
    if os.fork():
        os._exit(0)
    while os.getppid() == parent:
        time.sleep(0.01)
os.environ.pop("CCBRIDGE_TEST_FORBID_HOME", None)
os.environ["CCBRIDGE_HOME"] = sys.argv[1]
from ccbridge import termlaunch, termsess
termsess.OWN_HOME = os.path.realpath(sys.argv[1])
termlaunch.session_for(sys.argv[1], 1)
termsess.pane_dir("k", 1)
open(os.path.join(sys.argv[1], "done"), "w").close()
"""
# what the user types in a shell that runs before the suite starts: it opens the tab when told to
TYPED = r"""
: > "$HOME_DIR/up"
n=0; while [ ! -e "$HOME_DIR/go" ] && [ $n -lt 2400 ]; do sleep 0.05; n=$((n+1)); done
"$PY" -c "$WRITER" "$HOME_DIR"
"""
BOARD = "/usr/bin/python3 -m ccbridge.graphserver 8765 /x"


def wait_for(path, within=60):
    end = time.time() + within
    while not os.path.exists(path):
        assert time.time() < end, f"{path} never came"
        time.sleep(0.02)


class Case(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="ccbo", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.home = self.base / "real"
        (self.home / "term").mkdir(parents=True)
        self.env = dict(os.environ, PYTHONPATH=os.pathsep.join(
            [str(ROOT), str(Path(pytest.__file__).resolve().parents[1])]))


class TestRun(Case):
    """An inner run of three tests; the middle one does `body`."""

    def run_suite(self, body):
        (self.base / "conftest.py").write_text(textwrap.dedent(f"""
            import sys
            sys.path.insert(0, {str(TESTS)!r})
            import term_guard
            term_guard.real_homes = lambda inherited=None: [{str(self.home)!r}]
            import importlib.util
            spec = importlib.util.spec_from_file_location("ccbridge_tests_conftest", {str(TESTS / "conftest.py")!r})
            mod = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            globals().update({{k: v for k, v in vars(mod).items() if not k.startswith("__")}})
        """))
        (self.base / "test_inner.py").write_text(textwrap.dedent(f"""
            import os, subprocess, sys, time
            HOME, WRITER = {str(self.home)!r}, {WRITER!r}
            def wait_done():
                end = time.time() + 60
                while not os.path.exists(os.path.join(HOME, "done")) and time.time() < end:
                    time.sleep(0.02)
                assert os.path.exists(os.path.join(HOME, "done"))
            def test_before(): pass
            def test_middle():
                {body}
                wait_done()
            def test_after(): pass
            def test_last(): pass
        """))
        p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_inner.py"],
                           cwd=str(self.base), env=self.env, capture_output=True, text=True, timeout=180)
        return p.returncode, p.stdout + p.stderr

    def blamed_once(self, body):
        rc, out = self.run_suite(body)
        self.assertEqual(rc, 1, out)
        self.assertIn("4 passed, 1 error", out)
        self.assertIn("ERROR test_inner.py::test_middle", out)
        for name in ("sessions.json", "sessions.lock"):
            self.assertIn(name, out)
        self.assertNotIn("ignored", out)

    def test_suite_guard_owner_a_users_program_is_ignored_with_one_line(self):
        env = {k: v for k, v in self.env.items() if k != leftovers.ENV}          # the user's: no mark of a suite
        env.update(HOME_DIR=str(self.home), PY=sys.executable, WRITER=WRITER)
        p = subprocess.Popen(["/bin/sh"], env=env, cwd=str(self.base), stdin=subprocess.PIPE, start_new_session=True)
        self.addCleanup(p.wait)
        self.addCleanup(p.stdin.close)
        self.addCleanup(p.kill)
        p.stdin.write(TYPED.encode())
        p.stdin.flush()                                               # open: the shell stays, as the user's does
        wait_for(self.home / "up")
        rc, out = self.run_suite("open(os.path.join(HOME, 'go'), 'w').close()")
        self.assertEqual(rc, 0, out)
        self.assertIn("4 passed", out)
        lines = [x for x in out.splitlines() if "Terminal guard" in x]
        self.assertEqual(len(lines), 1, out)
        self.assertIn("3 new entries", lines[0])
        self.assertIn("sessions.json, sessions.lock", lines[0])

    def test_suite_guard_owner_a_child_of_a_test_fails_that_test_once(self):
        self.blamed_once("subprocess.run([sys.executable, '-c', WRITER, HOME], check=True)")

    def test_suite_guard_owner_a_detached_child_with_an_empty_environment_fails_once(self):
        self.blamed_once("subprocess.run([sys.executable, '-c', WRITER, HOME, 'orphan'], check=True, "
                         "start_new_session=True, env={'PYTHONPATH': os.environ['PYTHONPATH']})")


class TestSign(Case):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(term_guard, "real_homes", lambda inherited=None: [str(self.home)]),
                  mock.patch.object(term_guard.Watch, "WAIT", 0.0)):
            p.start()
            self.addCleanup(p.stop)
        self.term = self.home / "term"
        self.plain = {1: (0, 1, "s1", "init"), 10: (1, 10, "s10", "systemd --user"), 20: (10, 20, "s20", "terminal"),
                      21: (20, 21, "s21", "bash"), 30: (10, 30, "s30", BOARD), 40: (21, 40, "s40", "pytest"),
                      41: (40, 41, "s41", "a child of pytest")}
        self.out = term_guard.outsiders(self.plain, me=40)

    def chain(self, *pids):
        return [[p, f"s{p}"] for p in pids]

    def test_suite_guard_owner_which_ancestry_is_a_sure_sign(self):
        made = self.out.made
        self.assertTrue(made(self.chain(30, 10, 1)))              # the board itself, there before the run
        self.assertTrue(made(self.chain(99, 30, 10, 1)))          # its child
        self.assertTrue(made(self.chain(20, 10, 1)))              # a process above the suite, as the maker itself
        self.assertFalse(made(self.chain(99, 10, 1)))             # an orphan, adopted: anyone's
        self.assertFalse(made(self.chain(99, 21, 20, 10, 1)))     # below the suite's own shell: could be adopted there
        self.assertFalse(made(self.chain(99, 41, 40, 21, 20, 10, 1)))
        self.assertFalse(made(self.chain(41, 10, 1)))             # started by the suite before the look, now an orphan
        self.assertFalse(made(self.chain(1)))
        self.assertFalse(made([[99, "x"], [30, "another start"], [1, "s1"]]))      # the pid of another process now

    @unittest.skipUnless(os.path.isdir("/proc/self"), "needs /proc")
    def test_suite_guard_owner_a_process_of_another_part_of_the_suite_is_no_user(self):
        p = subprocess.Popen(["/bin/sleep", "60"], env={leftovers.ENV: "another run"}, start_new_session=True)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        end = time.time() + 10
        while p.pid not in leftovers.marked() and time.time() < end:
            time.sleep(0.02)
        self.assertIn(p.pid, leftovers.marked())
        out = term_guard.outsiders(self.plain, me=40, suites={30})
        self.assertFalse(out.made(self.chain(30, 10, 1)))
        self.assertFalse(out.made(self.chain(99, 30, 10, 1)))

    def test_suite_guard_owner_without_a_whole_look_nobody_is_excused(self):
        for plain in (None, {}, {40: (21, 40, "s40", "pytest"), 30: (1, 30, "s30", "board")}):
            out = term_guard.outsiders(plain, me=40)
            self.assertEqual((out.older, out.above), (frozenset(), frozenset()))
            self.assertFalse(out.made(self.chain(30, 1)))

    def test_suite_guard_owner_a_board_above_the_suite_may_have_adopted_the_maker(self):
        d = self.term / ("a" * 16)
        d.mkdir()
        (d / "owner.json").write_text(json.dumps({"chain": self.chain(99, 21, 20, 10, 1), "board": [21, "s21"]}))
        self.assertTrue(term_guard.foreign(str(d), (40, "s40"), set()))
        self.assertFalse(term_guard.foreign(str(d), (40, "s40"), {(20, "s20")}, self.out))

    def sessions(self, chain):
        """sessions.json written by a process with this ancestry."""
        with mock.patch.object(termsess, "OWN_HOME", os.path.realpath(self.home)), \
                mock.patch.object(proctree, "owner", lambda home: {"chain": chain, "board": None}):
            with termlaunch.sessions_lock(self.term):
                termlaunch.write_sessions(self.term, {"k": str(time.time())})

    def test_suite_guard_owner_a_later_write_of_the_run_is_told_once(self):
        w = term_guard.Watch((40, "s40"), self.out)
        self.sessions(self.chain(30, 10, 1))
        self.assertEqual(w.check(), [])
        self.sessions(self.chain(41, 40, 21, 20, 10, 1))              # the suite writes over the user's file
        self.assertEqual(w.check(), ["sessions.json"])
        self.sessions(self.chain(41, 40, 21, 20, 10, 1))
        self.assertEqual(w.check(), [])
        (self.term / "orchestrator.token").touch()                    # another entry: told too
        self.assertEqual(w.check(), ["orchestrator.token"])
        self.assertIn("1 new entry ", w.line())
        self.assertIn(": sessions.lock", w.line())

    def test_suite_guard_owner_an_in_place_write_over_the_users_file_is_told(self):
        w = term_guard.Watch((40, "s40"), self.out)
        self.sessions(self.chain(30, 10, 1))
        self.assertEqual(w.check(), [])
        f = self.term / "sessions.json"
        old = f.stat()
        f.write_text("{}")                                            # past ccbridge, the inode stays
        os.utime(f, ns=(old.st_atime_ns, old.st_mtime_ns + 1))        # whatever the file system's clock step
        self.assertEqual(f.stat().st_ino, old.st_ino)
        self.assertEqual(w.check(), ["sessions.json"])
        self.assertEqual(w.check(), [])

    def test_suite_guard_owner_another_record_in_an_ignored_pane_dir_is_told(self):
        w = term_guard.Watch((40, "s40"), self.out)
        d = self.term / ("b" * 16)
        d.mkdir()
        (d / "owner.json").write_text(json.dumps({"chain": self.chain(30, 10, 1)}))
        self.assertEqual(w.check(), [])
        (d / "state.json").write_text("{}")                           # its normal use: nothing to look at
        with mock.patch.object(term_guard, "new_entries", side_effect=AssertionError):
            self.assertEqual(w.check(), [])
        (d / "owner.json").unlink()
        self.assertEqual(w.check(), [d.name])

    def test_suite_guard_owner_a_service_manager_is_no_sign(self):
        for command in ("/usr/lib/systemd/systemd --user", "tmux new -s x", "/usr/libexec/gnome-terminal-server",
                        "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal", "sshd: ve@pts/0",
                        "/usr/bin/python3 /usr/bin/terminator", "/Applications/iTerm.app/Contents/MacOS/iTerm2", ""):
            # the suite run over ssh (21), so 50 is older and not above it; 5: what started 50, no server by its name
            plain = {1: (0, 1, "s1", "init"), 5: (1, 5, "s5", "a login"), 50: (5, 50, "s50", command),
                     21: (1, 21, "s21", "bash"), 40: (21, 40, "s40", "pytest"), 60: (50, 60, "s60", "bash")}
            made = term_guard.outsiders(plain, me=40).made
            self.assertFalse(made(self.chain(99, 50, 5, 1)), command)
            self.assertTrue(made(self.chain(50, 5, 1)), command)      # itself: it ran before, whoever asks it what
            self.assertTrue(made(self.chain(99, 60, 50, 5, 1)), command)      # the user's shell in it, there before
        for command in ("/usr/bin/python3 -m ccbridge.graphserver --port 1", "python3 -m ccbridge.ptyhost /x", "claude",
                        "node /x/claude --resume", "-bash", "/bin/zsh -l",
                        "/usr/bin/python3 -u -m ccbridge _runner /x"):
            self.assertTrue(term_guard.starts_for_user(command), command)
        self.plain[40] = (1, 40, "s40", "pytest")                     # not below 10, `systemd --user`
        w = term_guard.Watch((40, "s40"), term_guard.outsiders(self.plain, me=40))
        self.sessions(self.chain(99, 10, 1))
        self.assertEqual(w.check(), ["sessions.json", "sessions.lock"])

    def test_suite_guard_owner_an_unknown_server_is_no_sign(self):
        for command in ("/usr/bin/urxvtd -q -f", "kdeinit5: Running...", "/usr/bin/xfce4-session",
                        "/usr/sbin/anacron -s",
                        "/Applications/Visual Studio Code.app/Contents/MacOS/Electron", "a program nobody knows",
                        "/usr/bin/python3 -u /usr/bin/terminator", "/usr/bin/python3 -m supervisor.supervisord",
                        "python3 /x/server.py -m ccbridge.graphserver", "python3 -c x -m ccbridge",
                        "python3 -m ccbridgex",
                        "/bin/sh /x/serve.sh", "bash -c serve", "/Applications/Claude.app/Contents/MacOS/Claude",
                        "node /x/server.js claude", "node"):
            plain = {1: (0, 1, "s1", "init"), 50: (1, 50, "s50", command), 21: (1, 21, "s21", "bash"),
                     40: (21, 40, "s40", "pytest")}
            made = term_guard.outsiders(plain, me=40).made
            self.assertFalse(made(self.chain(99, 50, 1)), command)
            self.assertTrue(made(self.chain(50, 1)), command)         # itself: it ran before

    def during_the_wait(self, w, *steps):
        """check() with one of `steps` done at each of its waits."""
        todo, real = list(steps), time.sleep

        def sleep(s):
            if todo:
                todo.pop(0)()
            real(0.01)
        with mock.patch.object(term_guard.time, "sleep", sleep):
            told = w.check()
        self.assertEqual(todo, [])
        return told

    def pane(self, letter, *pids):
        d = self.term / (letter * 16)
        d.mkdir(exist_ok=True)
        (d / "owner.json").write_text(json.dumps({"chain": self.chain(*pids), "written": time.time()}))
        return d.name

    def test_suite_guard_owner_what_appears_during_the_wait_is_told(self):
        user, suite, f = (30, 10, 1), (41, 40, 21, 20, 10, 1), self.term / "sessions.json"
        w = term_guard.Watch((40, "s40"), self.out)
        w.WAIT = 0.3
        a = self.pane("a", *user)
        f.write_text("{}")                                            # the user's, its record not there yet
        told = self.during_the_wait(w, lambda: self.pane("b", *suite), lambda: self.pane("a", *suite),
                                    lambda: self.sessions(self.chain(*user)))
        self.assertEqual(told, [a, "b" * 16])
        self.assertEqual(w.check(), [])
        self.assertIn(": sessions.json, sessions.lock", w.line())

        f.write_text("{} ")                                           # nobody's; the user's own pane may join too
        self.assertEqual(self.during_the_wait(w, lambda: self.pane("c", *user)), ["sessions.json"])
        self.assertIn(": " + "c" * 16 + ", sessions.lock", w.line())

    def test_suite_guard_owner_a_stream_of_new_entries_does_not_hold_the_check(self):
        w = term_guard.Watch((40, "s40"), self.out)
        w.WAIT, made = 0.1, []

        def sleep(s, real=time.sleep):                                # a new one before the wait for the last one ends
            made.append(f"{len(made):016x}")
            (self.term / made[-1]).mkdir()
            real(0.05)
        (self.term / "sessions.json").write_text("{}")
        start = time.monotonic()
        with mock.patch.object(term_guard.time, "sleep", sleep):
            told = w.check()
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual(told, sorted(made + ["sessions.json"]))

    def test_suite_guard_owner_the_lock_is_recorded_at_once(self):
        seen = []

        def owner(home):                                              # a slow ps: what the guard could see meanwhile
            seen.append(sorted(os.listdir(self.term)))
            return {"chain": self.chain(30, 10, 1), "board": None}
        w = term_guard.Watch((40, "s40"), self.out)
        with mock.patch.object(termsess, "OWN_HOME", os.path.realpath(self.home)), \
                mock.patch.object(proctree, "owner", owner):
            with termlaunch.sessions_lock(self.term):
                self.assertEqual(seen, [[]])
                self.assertEqual(w.check(), [])                       # recorded before the caller's work
            with termlaunch.sessions_lock(self.term):
                pass
        self.assertEqual(len(seen), 1)                                # no ps for a lock that is there

    def test_suite_guard_owner_a_record_of_another_file_counts_for_nothing(self):
        w = term_guard.Watch((40, "s40"), self.out)
        self.sessions(self.chain(30, 10, 1))
        os.unlink(self.term / "sessions.json")
        (self.term / "sessions.json").write_text("{}")                # written past ccbridge: no record of its own
        self.assertEqual(w.check(), ["sessions.json"])
        (self.term / "sessions.owner.json").write_text("[]")
        self.assertEqual(term_guard.Watch((40, "s40"), self.out).check(), [])

    def test_suite_guard_owner_a_name_gone_again_stays_blamed(self):
        w = term_guard.Watch((40, "s40"), self.out)
        w.WAIT = 0.3
        (self.term / "sessions.json").write_text("{}")
        with mock.patch.object(term_guard.time, "sleep", lambda s: (self.term / "sessions.json").unlink(True)
                               if (self.term / "sessions.json").exists() else None):
            self.assertEqual(w.check(), ["sessions.json"])

    def test_suite_guard_owner_the_suite_itself_is_refused_the_real_home(self):
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home), config.FORBID_VAR: str(self.home)}):
            with self.assertRaisesRegex(RuntimeError, "refused"):
                termlaunch.session_for(str(self.base), 1)
        self.assertEqual(os.listdir(self.term), [])

    def test_suite_guard_owner_a_home_of_a_test_gets_no_record(self):
        with termlaunch.sessions_lock(self.term):
            termlaunch.write_sessions(self.term, {})
        self.assertEqual(sorted(os.listdir(self.term)), ["sessions.json", "sessions.lock"])



class Noting(unittest.TestCase):
    def test_suite_guard_owner_a_runners_noting_thread_does_not_outlive_its_test(self):
        """`spawn_child` called alone leaves one reading the job's files inside later tests' mocks."""
        from ccbridge import jobversion
        t = jobversion.Noting(mock.Mock())
        t.start()
        self.assertTrue(t.is_alive())
        leftovers.stop_noting()                      # conftest's `_no_noting_left` calls it after every test
        self.assertFalse(t.is_alive())


if __name__ == "__main__":
    unittest.main()

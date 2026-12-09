# -*- coding: utf-8 -*-
"""The Terminal guard (L1, tests/conftest.py) while the live board works: a pane dir the board (a process outside
this pytest's tree) makes in the real `~/.ccbridge/term/` during a suite is not a test failure; one this run makes
(this process or a child of it, code under test) still is. A stand-in "real home" only (`term_guard.real_homes`,
`termsess.OWN_HOME` patched); the stand-in board keeps the suite's refusal of the real home in its environment."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import term_guard
from term_helpers import ROOT

from ccbridge import proctree, termsess

# argv: fake home, key, pane, how[, pane dir of the host]. "board": a double fork (re-parented to launchd: the live
# board server is no descendant of the suite) that names itself in graph-server.pid (its argv carries
# " -m ccbridge.graphserver " as the real one's does), makes the dir, then lives until "stop-board" appears;
# "host": a double fork that records itself as the host of an existing pane dir (state.json, as ptyhost does) and
# whose child (a pane's shell) makes the dir; "orphan": a double fork with neither (a detached child of this run,
# review F1); "stay": made by this pytest's child (a test's leak).
MAKER = r"""
import json, os, subprocess, sys, time
home, key, pane, how = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
def detach():
    parent = os.getppid()
    if os.fork():
        os._exit(0)
    end = time.time() + 10
    while os.getppid() == parent and time.time() < end:
        time.sleep(0.01)
def make():
    from ccbridge import termsess
    termsess.OWN_HOME = os.path.realpath(home)
    return termsess.pane_dir(key, pane)
done = os.path.join(home, "term", "done-%s-%d" % (key, pane))
if how != "stay":
    detach()
if how == "board":
    with open(os.path.join(home, "graph-server.pid"), "w") as fh:
        fh.write("%d\n" % os.getpid())
    make()
    open(done, "w").close()
    end = time.time() + 60
    while not os.path.exists(os.path.join(home, "stop-board")) and time.time() < end:
        time.sleep(0.05)
    sys.exit(0)
if how == "host":
    start = " ".join(subprocess.run(["ps", "-o", "lstart=", "-p", str(os.getpid())], capture_output=True,
                                    text=True, env=dict(os.environ, LC_ALL="C")).stdout.split())
    with open(os.path.join(sys.argv[5], "state.json"), "w") as fh:
        json.dump({"state": "running", "host_pid": os.getpid(), "host_start": start}, fh)
    c = os.fork()
    if c == 0:
        make()
        os._exit(0)
    os.waitpid(c, 0)
else:
    make()
open(done, "w").close()
"""


class LiveBoardGuard(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="ccbg", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.home = self.base / ".ccbridge"
        (self.home / "term").mkdir(parents=True)
        p = mock.patch.object(term_guard, "real_homes", lambda inherited=None: [str(self.home)])
        p.start()
        self.addCleanup(p.stop)
        self.snap = getattr(term_guard, "snapshot", term_guard.real_entries)      # base code: names only
        self.me = term_guard.me() if hasattr(term_guard, "me") else None

    def new(self, before):
        if hasattr(term_guard, "new_entries"):
            return term_guard.new_entries(before, self.me)
        return sorted(term_guard.real_entries() - set(before))                  # the base guard's own check

    def make(self, key, pane, how, host_dir=None, graphserver=True):
        env = dict(os.environ, CCBRIDGE_HOME=str(self.home), PYTHONPATH=str(ROOT))   # the real-home refusal stays set
        argv = [sys.executable, "-c", MAKER, str(self.home), key, str(pane), how]
        if how == "host":
            argv.append(str(host_dir))
        if how == "board":
            argv += ["-m", "ccbridge.graphserver", "0"] if graphserver else []   # ignored by MAKER; ps shows it
            self.addCleanup(self.stop_board)
        p = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, start_new_session=(how != "stay"))
        self.assertEqual(p.wait(timeout=30), 0)
        done = self.home / "term" / f"done-{key}-{pane}"
        end = time.time() + 20
        while not done.exists() and time.time() < end:
            time.sleep(0.02)
        self.assertTrue(done.exists(), "the maker did not finish")
        with mock.patch.object(termsess, "OWN_HOME", os.path.realpath(self.home), create=True), \
                mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)}):
            return termsess.pane_path(key, pane)

    def stop_board(self):
        (self.home / "stop-board").write_text("")
        try:
            os.kill(int((self.home / "graph-server.pid").read_text().split()[0]), signal.SIGKILL)
        except (OSError, ValueError):
            pass

    def owner(self, d):
        with open(d / "owner.json", encoding="utf-8") as fh:
            return json.load(fh)["chain"]

    # -- P1: the live board's panes are not this run's ---------------------------------------------------------

    def test_live_board_pane_made_during_a_test_is_not_a_failure(self):
        before = self.snap()
        d = self.make("board", 1, "board")
        self.assertTrue(d.is_dir())
        # its "host": a process outside this tree, recorded running in the pane's state.json
        host = subprocess.Popen(["/bin/sleep", "30"], start_new_session=True, stdin=subprocess.DEVNULL)
        self.addCleanup(host.wait)
        self.addCleanup(host.kill)
        (d / "state.json").write_text(json.dumps({"state": "running", "host_pid": host.pid}))
        with term_guard.Recorder(termsess) as rec:
            pass                                          # the test itself started nothing
        self.assertEqual(rec.leftovers(), [])
        self.assertEqual(self.new(before), [], "a live-board pane failed the guard")

    def test_live_board_pane_owner_chain_lacks_this_pytest(self):
        d = self.make("board", 2, "board")
        chain = self.owner(d)
        self.assertTrue(chain, "no ancestry recorded")
        self.assertNotIn(os.getpid(), [x[0] for x in chain])
        self.assertFalse([n for n in os.listdir(d.parent) if n.startswith(".new-")], "temp dir left behind")

    def test_live_board_repo_rename_moves_an_old_pane_dir(self):
        old = self.home / "term" / ("a" * 16)
        old.mkdir()                                       # an old pane dir (no owner.json), there at the start
        before = self.snap()
        os.rename(old, self.home / "term" / ("b" * 16))   # the board's `repo rename` moves it
        self.assertEqual(self.new(before), [])

    def test_live_board_pane_shell_makes_a_pane(self):
        old = self.home / "term" / ("a" * 16)
        old.mkdir()                                       # a board pane there at the start; its shell makes one
        before = self.snap()
        self.make("shell", 1, "host", old)
        self.assertEqual(self.new(before), [])

    def test_live_board_new_pane_shell_makes_a_pane(self):
        before = self.snap()
        d = self.make("board", 3, "board")                # the board's new pane; its host's shell makes another
        self.make("shell", 2, "host", d)
        self.assertEqual(self.new(before), [])

    def test_live_board_pane_kept_after_the_board_restarts(self):
        before = self.snap()                              # round 3: board A makes a pane, board B replaces A
        d = self.make("board", 5, "board")
        a = int((self.home / "graph-server.pid").read_text().split()[0])
        self.assertEqual(self.new(before), [])
        b = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "-m", "ccbridge.graphserver", "0"],
                             stdin=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(b.wait)
        self.addCleanup(b.kill)
        (self.home / "graph-server.pid").write_text(f"{b.pid}\n")
        os.kill(a, signal.SIGKILL)
        end = time.time() + 10
        while term_guard.lstart(a) is not None and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(self.new(before), [], "a board pane failed the guard after a board restart")

    def test_live_board_owner_records_the_board(self):
        d = self.make("board", 6, "board")
        with open(d / "owner.json", encoding="utf-8") as fh:
            rec = json.load(fh)
        self.assertIn(rec["board"], rec["chain"])
        self.assertEqual(rec["board"][0], int((self.home / "graph-server.pid").read_text().split()[0]))

    # -- P2: what this run leaks is still caught ---------------------------------------------------------------

    def test_leak_by_a_test_child_is_caught(self):
        before = self.snap()
        d = self.make("leak", 1, "stay")
        self.assertIn(os.getpid(), [x[0] for x in self.owner(d)])
        self.assertEqual(self.new(before), [d.name])

    def test_leak_by_code_under_test_in_this_process_is_caught(self):
        before = self.snap()
        with mock.patch.object(termsess, "OWN_HOME", os.path.realpath(self.home), create=True), \
                mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)}):
            d = termsess.pane_dir("inproc", 3)
        self.assertEqual(self.new(before), [d.name])

    def test_leak_by_a_detached_test_child_is_caught(self):
        before = self.snap()                              # F1: a double fork cuts the chain; no board in it
        d = self.make("leak", 2, "orphan")
        self.assertEqual(self.new(before), [d.name])

    def test_leak_by_a_detached_test_child_while_the_board_runs_is_caught(self):
        self.make("board", 4, "board")
        before = self.snap()
        d = self.make("leak", 3, "orphan")
        self.assertEqual(self.new(before), [d.name])

    def test_leak_board_pid_reused_by_another_program_is_no_board(self):
        before = self.snap()                              # graph-server.pid names the maker, a live other program
        d = self.make("leak", 4, "board", graphserver=False)
        self.assertEqual(term_guard.board_server(), set())
        with open(d / "owner.json", encoding="utf-8") as fh:
            self.assertIsNone(json.load(fh)["board"])     # nor was it one when the dir was made
        self.assertEqual(self.new(before), [d.name])

    def test_leak_recorded_board_outside_the_chain_is_no_board(self):
        before = self.snap()                              # a "board" its chain does not hold: not trusted
        d = self.make("leak", 5, "orphan")
        rec = json.loads((d / "owner.json").read_text())
        rec["board"] = [12345, "Mon Jan  1 00:00:00 2001"]
        (d / "owner.json").write_text(json.dumps(rec))
        self.assertEqual(self.new(before), [d.name])

    def test_leak_without_a_readable_owner_is_caught(self):
        before = self.snap()
        term = self.home / "term"
        (term / ("c" * 16)).mkdir()                       # no owner.json: could not tell is never "not ours"
        (term / ("d" * 16)).mkdir()
        (term / ("d" * 16) / "owner.json").write_text(json.dumps({"chain": None}))   # its maker's ps failed
        (term / ("e" * 16)).mkdir()
        (term / ("e" * 16) / "owner.json").write_text("{not json")
        (term / "orchestrator.token").write_text("x")    # not a pane dir: never anyone else's
        self.assertEqual(self.new(before), ["c" * 16, "d" * 16, "e" * 16, "orchestrator.token"])

    def test_leak_check_matches_the_start_time_too(self):
        own = (os.getpid(), "Mon Jan  1 00:00:00 2001")   # same pid, another process (pid reuse): not this run
        d = self.make("reuse", 1, "stay")
        boards = {tuple(self.owner(d)[0])}                # say its maker were the board
        self.assertTrue(term_guard.foreign(d, (own[0], " ".join(own[1].split())), boards))
        self.assertFalse(term_guard.foreign(d, term_guard.me(), boards))   # this run in the chain: ours anyway
        pid, start = term_guard.me()
        if start is not None:
            self.assertIn([pid, start], self.owner(self.make("reuse", 2, "stay")))

    def test_leak_ancestry_none_when_ps_fails(self):
        with mock.patch.object(proctree, "_ps", lambda *a, **k: None):
            self.assertIsNone(proctree.ancestry())


if __name__ == "__main__":
    unittest.main()

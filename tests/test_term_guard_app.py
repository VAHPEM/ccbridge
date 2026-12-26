# -*- coding: utf-8 -*-
"""The Terminal guard and the user's app chats: a pane that a Claude app's chat opens through its own command server
(Desktop Commander, there before the suite) is not the suite's. Known by who can ask that server (`term_guard.
asked_by_claude_only`), never by its name alone: as soon as somebody else could, the guard blames the run as before.
Real processes in a made-up home; the stand-ins have the command lines of the real ones."""
import os
import shlex
import signal
import subprocess
import sys
import unittest
from unittest import mock

import leftovers
import term_guard
import test_suite_guard_owner as owner

from ccbridge import proctree

# the app: starts its command server with one end of a socket pair as stdin, and orders the line argv[3] when argv[2]/go is
# there. argv[4]: what makes the server one that others can ask, too
APP = r"""
import os, socket, subprocess, sys, time
server, home, order, how = sys.argv[1:]
mine, its = socket.socketpair()
more = []
if how == "listens":
    s = socket.socket(socket.AF_UNIX)
    s.bind(os.path.join(home, "sock"))
    s.listen(1)
    more = [s.fileno()]
if how == "a pipe":
    r, w = os.pipe()
p = subprocess.Popen(["node", server], executable="/bin/sh", stdin=r if how == "a pipe" else its, pass_fds=more)
its.close()
if how == "leaked":
    subprocess.Popen(["/bin/sleep", "100"], pass_fds=[mine.fileno()])
with open(os.path.join(home, "up.tmp"), "w") as fh:
    fh.write(str(p.pid))
os.rename(os.path.join(home, "up.tmp"), os.path.join(home, "up"))
end = time.time() + 100
while time.time() < end and not os.path.exists(os.path.join(home, "go")):
    time.sleep(0.05)
mine.sendall(order.encode() + b"\n")
time.sleep(max(0, end - time.time()))
"""
SERVER = 'while read -r line; do /bin/sh -c "$line"; done\n'


@unittest.skipUnless(sys.platform.startswith("linux"), "who holds the other end of a socket is asked of Linux")
class TestAppChat(owner.Case):
    def app(self, how="", client="claude-desktop", server="desktop-commander"):
        """A running app -> the pid of its command server."""
        home = self.home if not how else self.base / how.replace(" ", "-")
        home.mkdir(exist_ok=True)
        folder = self.base / f"{client}-{server}-{how}".replace(" ", "-")
        folder.mkdir()
        (folder / server).write_text(SERVER)
        (folder / client).symlink_to(os.path.realpath(sys.executable))
        env = {k: v for k, v in self.env.items() if k != leftovers.ENV}          # the user's: no mark of a suite
        order = " ".join(map(shlex.quote, (sys.executable, "-c", "import os; exec(os.environ['WRITER'])", str(self.home))))
        (home / "up").unlink(missing_ok=True)
        p = subprocess.Popen([str(folder / client), "-c", APP, str(folder / server), str(home), order, how],
                             env=dict(env, WRITER=owner.WRITER), stdin=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(p.wait)
        self.addCleanup(os.killpg, p.pid, signal.SIGKILL)
        owner.wait_for(home / "up")
        return int((home / "up").read_text())

    def look(self, *servers):
        """The process table, with the apps of `servers` as what a real one is: no child of this pytest."""
        plain = proctree._ps(proctree.PS_NOENV)
        for app in {plain[p][0] for p in servers}:
            plain[app] = (1,) + plain[app][1:]
        return plain

    def run_suite(self, home):
        go = str(home / "go")
        return owner.TestRun.run_suite(self, f"open({go!r}, 'w').close()")

    def test_load_robust_guard_app_chat_pane_is_not_blamed(self):
        self.app()
        rc, out = self.run_suite(self.home)
        self.assertEqual(rc, 0, out)
        self.assertIn("4 passed", out)
        self.assertEqual(len([x for x in out.splitlines() if "Terminal guard" in x]), 1, out)
        self.assertIn("3 new entries", out)

    def blamed(self, rc, out):
        self.assertEqual(rc, 1, out)
        self.assertIn("4 passed, 1 error", out)
        self.assertIn("ERROR test_inner.py::test_middle", out)
        self.assertIn("sessions.json", out)
        self.assertNotIn("ignored", out)

    def test_load_robust_guard_asked_program_is_still_blamed(self):
        """The same server, but another process than the app holds an end through which it can be asked."""
        self.app("leaked")
        self.blamed(*self.run_suite(self.base / "leaked"))

    def test_load_robust_guard_detached_child_is_still_blamed(self):
        """A child of the suite, cut off from it by a double fork, while an app chat's server that is known runs."""
        server = self.app()
        self.assertIn(server, term_guard.asked_by_claude_only(self.look(server)))
        self.blamed(*owner.TestRun.run_suite(
            self, "subprocess.run([sys.executable, '-c', WRITER, HOME, 'orphan'], check=True, start_new_session=True, "
                  "env={'PYTHONPATH': os.environ['PYTHONPATH']})"))

    def test_load_robust_guard_only_a_server_nobody_else_can_ask_is_known(self):
        good = {self.app(), self.app(client="claude")}
        bad = {what: self.app(**kw) for what, kw in {
            "another process holds the app's end": {"how": "leaked"},
            "it takes connections": {"how": "listens"},
            "its stdin is a pipe, whoever has the other end": {"how": "a pipe"},
            "no Claude app asks it": {"client": "some-app"},
            "another program": {"server": "server.js"}}.items()}
        plain = self.look(*good, *bad.values())
        known = {pid for pid, start in term_guard.outsiders(plain).known}
        self.assertLessEqual(good, known)
        self.assertEqual({what for what, pid in bad.items() if pid in known}, set())
        for name in ("listening", "unix_peer"):                                  # the kernel does not say: not known
            with mock.patch.object(term_guard, name, lambda *a: None):
                self.assertFalse(good & term_guard.asked_by_claude_only(plain))
        with mock.patch.object(term_guard, "sockets", lambda pid: None):
            self.assertEqual(term_guard.asked_by_claude_only(plain), set())

    def test_load_robust_guard_a_server_above_the_suite_may_have_adopted_the_maker(self):
        server = self.app()
        plain = self.look(server)
        row = plain[server]
        chain = [[99999999, "x"], [server, row[2]], [1, plain[1][2]]]
        self.assertTrue(term_guard.outsiders(plain).made(chain))
        plain[os.getpid()] = (server,) + plain[os.getpid()][1:]                  # an app chat runs the suite itself
        self.assertFalse(term_guard.outsiders(plain).made(chain))


if __name__ == "__main__":
    unittest.main()
